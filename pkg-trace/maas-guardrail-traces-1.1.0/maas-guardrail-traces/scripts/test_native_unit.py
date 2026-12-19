"""Offline checks for NeMo configuration clones and reversible JSON patches."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, call

import native as n

try:
    import yaml
except ImportError:
    yaml = None


TRACING = ("tracing: # retain comments\n"
           "  enabled: true\n"
           "  adapters:\n"
           "    - name: OpenTelemetry\n")
FLAG = "  enable_content_capture: true"
CATALOG_NS = "redhat-ods-applications"


@unittest.skipIf(yaml is None, "PyYAML is required to inspect NeMo configuration")
class ConfigMaps(unittest.TestCase):
    def test_edit_only_capture_flag(self):
        prefix = "# tenant configuration\nrails: {input: {flows: [pii]}}\n"
        data = prefix + TRACING
        self.assertEqual(n.amended(data), data.replace("  enabled:", FLAG + "\n  enabled:"))
        data += "  enable_content_capture: false # retain this too\n"
        self.assertEqual(n.amended(data), data.replace("false", "true"))

    def test_append_new_tracing(self):
        data = "models: []\n# retain\n"
        result = n.amended(data)
        self.assertTrue(result.startswith(data))
        self.assertEqual(yaml.safe_load(result), {
            "models": [], "tracing": {"enabled": True, "enable_content_capture": True,
                                      "span_format": "opentelemetry", "adapters": [{"name": "OpenTelemetry"}]}})

    def test_refuse_ambiguous_or_unexpected_tracing(self):
        for data in ("[]", "value: [", "a: &a 1\nb: *a", "a: 1\na: 2", "tracing: null",
                     "tracing:\n  enabled: true\n  adapters: null",
                     TRACING.replace("true", "false"), TRACING.replace("OpenTelemetry", "other"),
                     TRACING + FLAG, TRACING + "  enable_content_capture: 'false'\n"):
            with self.subTest(data=data), self.assertRaises(n.Stop):
                n.amended(data)

    def test_refuse_unreviewed_adapters(self):
        for extra in ("    - name: FileSystem\n", "    - name: OpenTelemetry\n", "      endpoint: other\n"):
            with self.subTest(extra=extra), self.assertRaises(n.Stop):
                n.amended(TRACING + extra)

    def test_clone_fork_and_catalog_preserving_other_files(self):
        for ident, name, namespace in (
                ("default-pii", "tenant-fork-pii", n.NS),
                ("default-injection", n.CATALOG + "default-injection", CATALOG_NS),
                ("default-pii", n.CATALOG + "default-pii-fork", n.NS)):
            with self.subTest(name=name):
                config = {"name": ident, "configMaps": ["shared-rules", name]}
                cm = {"metadata": {"name": name, "namespace": namespace, "resourceVersion": "5"},
                      "data": {"config.yml": TRACING, "rules.co": "# custom rules", "other.yaml": "x: 1"}}
                before = deepcopy((config, cm))
                client = Mock()
                client.get.side_effect = [{"data": {"extra.co": "# extra"}}, cm]
                row, clone = n.source(client, config, CATALOG_NS)
                self.assertEqual(client.mock_calls, [call.get("configmaps", n.NS, "shared-rules"),
                                                     call.get("configmaps", namespace, name)])
                self.assertEqual((config, cm), before)
                expected = dict(cm["data"], **{"config.yml": n.amended(TRACING)})
                target = "oss-capture-" + ident + "-" + n.sha(expected)[:12]
                self.assertEqual(row, {"id": ident, "index": 1, "previous": name, "clone": target})
                self.assertEqual(clone, {
                    "apiVersion": "v1", "kind": "ConfigMap", "immutable": True, "data": expected,
                    "metadata": {"name": target, "namespace": n.NS, "labels": {n.KEY: n.OWNER}}})

    def test_refuse_ambiguous_or_nontext_source(self):
        for cm in ({"data": {"config.yml": TRACING, "other.yaml": TRACING}},
                   {"data": {"config.yaml": TRACING}, "binaryData": {"extra": "AA=="}},
                   {"data": {"rules.co": "# rules only"}}):
            client = Mock()
            client.get.return_value = cm
            with self.subTest(cm=cm), self.assertRaises(n.Stop):
                n.source(client, {"name": "default-pii", "configMaps": ["fork"]}, CATALOG_NS)


def resource(spec):
    return {"metadata": {"uid": "abc", "resourceVersion": "17"}, "spec": spec}


def provider(old=None):
    entries = [{"name": "OTHER", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}}]
    if old is not None:
        entries.insert(0, {"name": n.ENV, "value": old})
    rows = [{"id": ident, "index": i, "previous": name, "clone": "oss-capture-" + ident + "-ab0123456789"}
            for i, (ident, name) in enumerate(zip(n.IDS, ("tenant-pii", n.CATALOG + "default-injection")))]
    configs = [{"name": row["id"], "configMaps": ["extra"] * row["index"] + [row["previous"]]}
               for row in reversed(rows)]
    return resource({"aiGatewayMode": True, "nemoConfigs": configs, "env": entries}), {
        "maps": rows, "previous_env": old}


def traces(exporter="otlp/tempo"):
    groups = [{"context": "resource", "statements": ['keep_keys(attributes, ["service.name"])']},
              {"context": "spanevent", "statements": ['delete_matching_keys(attributes, ".*")',
                                                       'set(name, "nemo.event")']},
              {"context": "scope", "statements": ['delete_matching_keys(attributes, ".*")']},
              {"context": "span", "statements": ['set(name, "nemo.check")',
                  'keep_keys(attributes, ["nemo.check", "nemo.phase", "nemo.stopped"])']}]
    return resource({"config": {
        "service": {"pipelines": {"traces": {"receivers": ["otlp"], "exporters": [exporter],
                    "processors": ["memory_limiter", "transform/privacy", "batch"]}}},
        "exporters": {exporter: {"endpoint": "tempo-nemo-gateway.nemo-observe.svc:4317",
                                 "headers": {"X-Scope-OrgID": "nemo-guardrails"},
                                 "auth": {"authenticator": "bearertokenauth"}, "tls": {"ca_file": "/ca.pem"}}},
        "processors": {"transform/privacy": {"error_mode": "propagate", "trace_statements": groups}}}})


class Patches(unittest.TestCase):
    def check_patch(self, doc, result, expected, edits):
        ops, spec = result
        self.assertEqual(spec, expected)
        self.assertEqual(ops, [
            {"op": "test", "path": "/metadata/uid", "value": "abc"},
            {"op": "test", "path": "/metadata/resourceVersion", "value": "17"},
            *edits])

    def test_provider_and_rollback(self):
        for old in (None, "false", "0"):
            with self.subTest(old=old):
                doc, info = provider(old)
                original = deepcopy(doc)
                active = deepcopy(doc["spec"])
                enable, undo = [], []
                for i, row in enumerate(reversed(info["maps"])):
                    j = row["index"]
                    path = f"/spec/nemoConfigs/{i}/configMaps/{j}"
                    active["nemoConfigs"][i]["configMaps"][j] = row["clone"]
                    enable.append(dict(op="replace", path=path, value=row["clone"]))
                    undo.append(dict(op="replace", path=path, value=row["previous"]))
                if old is None:
                    entry = dict(name=n.ENV, value="true")
                    active["env"].append(entry)
                    enable.append(dict(op="add", path="/spec/env/-", value=entry))
                    undo.append(dict(op="remove", path="/spec/env/1"))
                else:
                    active["env"][0]["value"] = "true"
                    enable.append(dict(op="replace", path="/spec/env/0/value", value="true"))
                    undo.append(dict(op="replace", path="/spec/env/0/value", value=old))
                self.check_patch(doc, n.change_provider(doc, info, True), active, enable)
                self.assertEqual(doc, original)
                updated = resource(deepcopy(active))
                self.check_patch(updated, n.change_provider(updated, info, False), original["spec"], undo)
                self.assertEqual(updated["spec"], active)

    def test_empty_and_missing_env_list(self):
        doc, info = provider()
        doc["spec"]["env"] = []
        _, active = n.change_provider(doc, info, True)
        self.assertEqual(active["env"], [{"name": n.ENV, "value": "true"}])
        self.assertEqual(n.change_provider(resource(active), info, False)[1], doc["spec"])
        del doc["spec"]["env"]
        with self.assertRaises(n.Stop):
            n.change_provider(doc, info, True)

    def test_refuse_provider_drift_in_either_direction(self):
        for on in (True, False):
            doc, info = provider("false")
            if not on:
                doc = resource(n.change_provider(doc, info, True)[1])
            for kind in ("config", "flag", "duplicate", "indirect", "missing"):
                changed = deepcopy(doc)
                spec = changed["spec"]
                if kind == "config":
                    spec["nemoConfigs"][1]["configMaps"][0] = "other"
                elif kind == "flag":
                    spec["env"][0]["value"] = "0"
                elif kind == "duplicate":
                    spec["env"].append(spec["env"][0])
                elif kind == "indirect":
                    spec["env"][0] = {"name": n.ENV, "valueFrom": {}}
                else:
                    spec["env"].pop(0)
                with self.subTest(on=on, kind=kind), self.assertRaises(n.Stop):
                    n.change_provider(changed, info, on)

    def test_collector_and_rollback(self):
        path = "/spec/config/processors/transform~1privacy/trace_statements/"
        for exporter in ("otlp/tempo", "otlp_grpc/tempo"):
            doc = traces(exporter)
            active = deepcopy(doc["spec"])
            groups = active["config"]["processors"]["transform/privacy"]["trace_statements"]
            groups[3]["statements"][1] = ('keep_keys(attributes, ["nemo.check", "nemo.phase", "nemo.stopped", '
                                         '"guardrails.request.input", "guardrails.rail.input"])')
            groups[3]["statements"].append(n.GUARD)
            groups[1]["statements"] = [
                'delete_matching_keys(attributes, ".*") where name != "guardrails.user_message"',
                'keep_keys(attributes, ["user_message", "message", "content", "guardrails.user_message", '
                '"text", "body", "user_message.content"]) where name == "guardrails.user_message"',
                'set(name, "nemo.event") where name != "guardrails.user_message"']
            for on, current, expected in ((True, doc, active), (False, resource(active), doc["spec"])):
                with self.subTest(exporter=exporter, on=on):
                    self.assertEqual(n.collector(current["spec"]), (3, 1, 1, not on))
                    target = expected["config"]["processors"]["transform/privacy"]["trace_statements"]
                    original = deepcopy(current)
                    self.check_patch(current, n.change_collector(current, on), expected, [
                        dict(op="replace", path=path + "3/statements", value=target[3]["statements"]),
                        dict(op="replace", path=path + "1/statements", value=target[1]["statements"])])
                    self.assertEqual(current, original)
                    with self.assertRaises(n.Stop):
                        n.change_collector(current, not on)

    def test_input_guard_required_for_capture(self):
        active = n.change_collector(traces(), True)[1]
        lines = active["config"]["processors"]["transform/privacy"]["trace_statements"][3]["statements"]
        self.assertEqual(lines.pop(), 'delete_key(attributes, "guardrails.rail.input") where attributes["nemo.phase"] != "input"')
        with self.assertRaises(n.Stop):
            n.collector(active)

    def test_refuse_untrusted_exporter(self):
        for changes in ({"headers": {"X-Scope-OrgID": "other"}}, {"endpoint": "other:4317"}, {"auth": {}},
                        {"headers": {"X-Scope-OrgID": "other", "x-scope-orgid": "nemo-guardrails"}},
                        {"tls": {}}, {"tls": {"ca_file": "/ca.pem", "insecure": True}},
                        {"tls": {"ca_file": "/ca.pem", "insecure_skip_verify": True}}):
            doc = traces()
            doc["spec"]["config"]["exporters"]["otlp/tempo"].update(changes)
            with self.subTest(changes=changes), self.assertRaises(n.Stop):
                n.change_collector(doc, True)

    def test_refuse_privacy_drift(self):
        for kind in ("span", "spanevent", "error_mode", "pipeline"):
            cfg = traces()["spec"]["config"]
            privacy = cfg["processors"]["transform/privacy"]
            if kind == "error_mode":
                privacy["error_mode"] = "ignore"
            elif kind == "pipeline":
                cfg["service"]["pipelines"]["traces"]["processors"].remove("transform/privacy")
            else:
                group = next(g for g in privacy["trace_statements"] if g["context"] == kind)
                group["statements"][-1] = 'keep_keys(attributes, ["unexpected"])'
            with self.subTest(kind=kind), self.assertRaises(n.Stop):
                n.collector({"config": cfg})


if __name__ == "__main__":
    unittest.main()
