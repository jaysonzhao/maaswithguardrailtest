"""Offline checks for doctor.py. Simulate only the API fields and JSON Patch paths used."""
import contextlib
import io
import json
import re
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import doctor as d


def healthy():
    pii = [{"ref": {"name": "oss-checks"}, "checks": ["pii"]}]
    injection = [{"ref": {"name": "oss-checks"}, "checks": ["prompt-injection"]}]
    docs = {k: {"metadata": {"name": name, "namespace": ns, "uid": "uid-" + k, "generation": 3,
                             "resourceVersion": "17"}, "spec": {}, "status": {}}
            for k, (_, ns, name) in d.OBJECTS.items()}
    docs["tenant"]["spec"]["guardrails"] = pii
    docs["tenant"]["status"] = {"tenantNamespace": d.NS,
                                "gatewayRef": {"name": "maas-default-gateway", "namespace": d.INGRESS}}
    docs["config"]["spec"]["apiTranslation"] = {"enabled": False}
    docs["gateway"]["spec"]["listeners"] = [{"protocol": "HTTPS", "port": 443, "hostname": "ai.example.test"}]
    docs["model"]["spec"]["modelRef"] = {"kind": "LLMInferenceService", "name": "gpt-oss-20b"}
    docs["model"]["status"] = {"phase": "Ready", "resolvedTenantRef": d.NS}
    for tier in ("free", "premium"):
        docs[tier]["status"]["phase"] = "Active"
        docs[tier]["spec"]["modelRefs"] = [
            {"namespace": "llm", "name": "another-model", "guardrails": [{"ref": {"name": "other"}}]},
            {"namespace": "llm", "name": "gpt-oss-20b"},
        ]
    docs["premium"]["spec"]["modelRefs"][1]["guardrails"] = injection
    docs["policy"]["spec"] = {
        "provider": {"nemo": {"ref": {"name": "oss-nemo"}}, "timeout": "10s"},
        "checks": [{"name": "pii", "configId": "default-pii", "phases": ["Input", "Output"]},
                   {"name": "prompt-injection", "configId": "default-injection", "phases": ["Input"]}]}
    docs["nemo"]["spec"] = {"aiGatewayMode": True, "nemoConfigs": [
        {"name": "default-pii", "configMaps": ["oss-default-pii"]},
        {"name": "default-injection", "configMaps": ["trustyai-service-operator-nemo-guardrails-default-injection"]}]}
    for key, condition in (("policy", "Accepted"), ("nemo", "DeploymentReady")):
        docs[key]["status"]["conditions"] = [{"type": condition, "status": "True", "observedGeneration": 3}]
    return docs


class OfflineCluster:
    server = "https://api.example.test:6443"

    def __init__(self):
        self.docs = healthy()
        self.targets = {obj: key for key, obj in d.OBJECTS.items()}
        self.filters = "ai_guardrails: [default-pii, default-injection]\ntimeout_ms: 10000\nother: private-text"
        self.patches = []

    def get(self, kind, ns, name):
        if kind == "configmaps":
            return {"data": {"extproc.yaml": self.filters}}
        if kind == "deployments.apps":
            return {"metadata": {"generation": 4}, "spec": {"replicas": 1},
                    "status": {"availableReplicas": 1, "updatedReplicas": 1, "replicas": 1,
                               "observedGeneration": 4}}
        if kind.startswith("tempomonolithics"):
            return {"spec": {"multitenancy": {"mode": "openshift", "enabled": True,
                                              "authentication": [{"tenantName": "nemo-guardrails"}]}}}
        return deepcopy(self.docs[self.targets[kind, ns, name]])

    def run(self, *args):
        if args[0] != "logs":
            raise AssertionError("Unexpected command")
        return "guardrail timeout private-text"

    def patch(self, target, ops, dry):
        self.patches.append((target, ops, dry))
        doc = self.get(*target)
        for op in ops:
            *parts, key = op["path"].split("/")[1:]
            parent = doc
            for part in parts:
                parent = parent[int(part)] if isinstance(parent, list) else parent[part]
            if op["op"] == "test":
                if parent[key] != op["value"]:
                    raise d.Stop("Conflict")
            elif op["op"] == "remove":
                del parent[key]
            elif op["op"] in ("replace", "add"):
                parent[key] = deepcopy(op["value"])
            else:
                raise AssertionError("Unexpected operation")
        if not dry:
            doc["metadata"]["resourceVersion"] = str(int(doc["metadata"]["resourceVersion"]) + 1)
            self.docs[self.targets[target]] = deepcopy(doc)
        return doc


class TestDoctor(unittest.TestCase):
    def setUp(self):
        self.api = OfflineCluster()
        self.docs = self.api.docs
        self.slot = self.docs["premium"]["spec"]["modelRefs"][1]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.backup = Path(directory.name) / "undo.json"

    def invoke(self, *args, expected=0):
        if args[0] != "check":
            args = (*args, "--server", self.api.server)
        stream = io.StringIO()
        with patch.object(d, "Cluster", return_value=self.api), contextlib.redirect_stdout(stream), \
                contextlib.redirect_stderr(stream):
            result = d.main(list(args))
        self.assertEqual(result, expected, stream.getvalue())
        return stream.getvalue()

    def preview(self, *args):
        before = deepcopy(self.docs)
        output = self.invoke(*args)
        self.assertEqual(before, self.docs)
        self.assertTrue(self.api.patches[-1][2])
        return re.search(r"Plan code ([a-f0-9]+)", output).group(1)

    def apply(self, *args):
        code = self.preview(*args)
        backup = ["--backup", str(self.backup)] if args[0] == "repair" else []
        self.invoke(*args, "--apply", "--confirm", code, *backup)

    def test_healthy_and_incomplete_filters(self):
        out = self.invoke("check", "--logs")
        self.assertIn("Combined oss-checks Free pii\n", out)
        self.assertIn("Combined oss-checks Premium pii, prompt-injection", out)
        self.assertIn("timeout 1", out)
        self.assertNotIn("private-text", out)
        self.api.filters = self.api.filters.replace("default-pii", "default-pii-other")
        self.invoke("check", expected=2)
        self.assertFalse(self.api.patches)

    def test_missing_both_restore_shared_first(self):
        del self.docs["tenant"]["spec"]["guardrails"]
        del self.slot["guardrails"]
        out = self.invoke("check", expected=2)
        for name in ("pii", "injection"):
            self.assertIn("MISSING " + name, out)
        self.invoke("repair", "injection", expected=1)
        self.assertFalse(self.api.patches)
        self.apply("repair", "pii")
        self.assertEqual(self.docs["tenant"]["spec"]["guardrails"], d.binding("pii"))
        self.preview("repair", "injection")

    def test_invalid_scope_or_stale_readiness_stops_before_preview(self):
        for key, field, value in [
            ("free", "guardrails", d.binding("injection")),
            ("free", "guardrails", [{"ref": {"name": "oss-checks"}}]),
            ("premium", "guardrails", d.binding("injection")),
            ("tenant", "guardrails", [{"ref": {"name": "foreign"}}]),
            ("config", "apiTranslation", {"enabled": True}),
            ("model", "guardrails", d.binding("pii")),
        ]:
            with self.subTest(key=key, value=value), patch.dict(self.docs[key]["spec"], {field: value}):
                self.invoke("repair", "timeout", "--confirmed-timeout", "--seconds", "25", expected=1)
        self.docs["policy"]["metadata"]["generation"] += 1
        self.invoke("repair", "timeout", "--confirmed-timeout", "--seconds", "25", expected=1)
        self.assertFalse(self.api.patches)

    def test_timeout_requires_evidence_bounded_increase_and_complete_bindings(self):
        for args in (["--seconds", "25"], ["--confirmed-timeout"],
                     *[["--confirmed-timeout", "--seconds", s] for s in ("0", "9", "10", "60")]):
            self.invoke("repair", "timeout", *args, expected=1)
        del self.slot["guardrails"]
        self.invoke("repair", "timeout", "--confirmed-timeout", "--seconds", "25", expected=1)
        self.assertFalse(self.api.patches)

    def test_apply_and_undo_preserve_all_other_specs(self):
        for choice in ("injection", "pii", "timeout"):
            with self.subTest(choice=choice):
                target = d.FIXES[choice]
                spec = self.docs[target]["spec"]
                args = []
                if choice == "injection":
                    del spec["modelRefs"][1]["guardrails"]
                elif choice == "pii":
                    spec["guardrails"] = []
                else:
                    args = ["--confirmed-timeout", "--seconds", "25"]
                before = {k: deepcopy(v["spec"]) for k, v in self.docs.items()}
                expected = {k: v["spec"] for k, v in healthy().items()}
                if choice == "timeout":
                    expected["policy"]["provider"]["timeout"] = "25s"
                self.apply("repair", choice, *args)
                self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(self.backup.read_text())["uid"], "uid-" + target)
                self.assertEqual({k: v["spec"] for k, v in self.docs.items()}, expected)
                self.apply("rollback", "--from-file", str(self.backup))
                self.assertEqual({k: v["spec"] for k, v in self.docs.items()}, before)
                for obj, ops, dry in self.api.patches:
                    self.assertEqual(obj, d.OBJECTS[target])
                    self.assertEqual([(op["op"], op["path"]) for op in ops[:2]],
                                     [("test", "/metadata/uid"), ("test", "/metadata/resourceVersion")])
                    self.assertEqual(sum(op["op"] != "test" for op in ops), 1)
                self.api.patches.clear()
                self.backup.unlink()
                self.docs.update(healthy())

    def test_tracecontext_repair_only_on_explicit_supported_override(self):
        args = ["repair", "tracecontext", "--confirmed-extraction"]
        self.invoke(*args, expected=1)
        spec = self.docs["nemo"]["spec"]
        for value in ("tracecontext", "tracecontext,baggage", "b3", "other", ""):
            spec["env"] = [{"name": "OTEL_PROPAGATORS", "value": value}]
            self.invoke(*args, expected=1)
        spec["env"] = [{"name": "OTEL_PROPAGATORS", "valueFrom": {}}]
        self.invoke(*args, expected=1)
        self.assertFalse(self.api.patches)
        for value, assigned in (("none", "tracecontext"), ("baggage", "tracecontext,baggage")):
            spec = self.docs["nemo"]["spec"]
            spec["env"] = [{"name": "PRIVATE", "value": "private-text"},
                           {"name": "OTEL_PROPAGATORS", "value": value}]
            self.invoke("repair", "tracecontext", expected=1)
            before = deepcopy(spec)
            self.apply(*args)
            self.assertEqual(self.docs["nemo"]["spec"]["env"][1]["value"], assigned)
            self.assertNotIn("private-text", self.backup.read_text())
            self.apply("rollback", "--from-file", str(self.backup))
            self.assertEqual(before, self.docs["nemo"]["spec"])
            self.backup.unlink()

    def test_stale_condition_and_timeout_comparison(self):
        cond = self.docs["policy"]["status"]["conditions"][0]
        cond["observedGeneration"] = 0
        self.assertEqual(d.current_condition(self.docs["policy"], "Accepted"), "stale")
        cond["observedGeneration"] = 3
        from test_correlation import ROW, T
        self.backup.write_text(json.dumps({"version":1,"rows":[dict(ROW, http=500, end_ns=T+11_000_000_000)]}))
        out = self.invoke("check", "--run", str(self.backup), expected=2)
        self.assertIn("compare with provider timeout logs", out)

    def test_readiness_only_race(self):
        del self.slot["guardrails"]
        code = self.preview("repair", "injection")
        original = self.api.patch
        def change_status(*a):
            r = original(*a)
            self.docs["model"]["status"]["phase"] = "Pending"
            return r
        with patch.object(self.api, "patch", side_effect=change_status):
            self.invoke("repair", "injection", "--apply", "--confirm", code, "--backup", str(self.backup), expected=1)
        self.assertTrue(all(dry for _, _, dry in self.api.patches))

    def test_rollback_rejects_changed_spec_recreated_uid_and_other_server(self):
        del self.slot["guardrails"]
        self.apply("repair", "injection")
        self.api.patches.clear()
        obj = self.docs["premium"]
        for field, changes in (("metadata", {"uid": "replacement"}), ("spec", {"other": 1})):
            with patch.dict(obj[field], changes):
                self.invoke("rollback", "--from-file", str(self.backup), expected=1)
        self.api.server = "https://other.example.test"
        self.invoke("rollback", "--from-file", str(self.backup), expected=1)
        self.assertFalse(self.api.patches)

    def test_dry_run_drift_and_racing_dependency_block_write(self):
        del self.slot["guardrails"]
        code = self.preview("repair", "injection")
        args = ["repair", "injection", "--apply", "--confirm", code, "--backup", str(self.backup)]
        preview = self.api.patch

        def drift(target, ops, dry):
            result = preview(target, ops, dry)
            result["spec"]["unexpected"] = True
            return result

        def race(target, ops, dry):
            result = preview(target, ops, dry)
            self.docs["nemo"]["metadata"]["uid"] = "recreated"
            return result

        for simulate in (drift, race):
            with patch.object(self.api, "patch", side_effect=simulate):
                self.invoke(*args, expected=1)
            self.assertFalse(self.backup.exists())
            self.assertTrue(all(dry for _, _, dry in self.api.patches))

    def test_no_write_with_missing_backup_wrong_code_or_new_dependency(self):
        del self.slot["guardrails"]
        args = ["repair", "injection"]
        code = self.preview(*args)
        self.assertFalse(self.backup.exists())
        args += ["--apply", "--confirm"]
        self.invoke(*args, code, expected=1)
        backup = ["--backup", str(self.backup)]
        self.invoke(*args, "invalid", *backup, expected=1)
        self.backup.write_text("existing")
        self.invoke(*args, code, *backup, expected=1)
        self.assertEqual(self.backup.read_text(), "existing")
        self.backup.unlink()
        self.docs["nemo"]["metadata"]["uid"] = "new"
        self.invoke(*args, code, *backup, expected=1)
        self.assertTrue(all(dry for _, _, dry in self.api.patches))
        self.assertFalse(self.backup.exists())


if __name__ == "__main__":
    unittest.main()
