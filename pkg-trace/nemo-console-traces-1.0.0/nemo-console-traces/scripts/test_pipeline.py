"""Exercise trace staging on a simulated OpenShift API with no real credentials."""
from copy import deepcopy
import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import pipeline as p
import backend as b

spec = importlib.util.spec_from_file_location("ne_cli", Path(__file__).with_name("trace.py"))
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)

NS, WNS, APPS = "nemo-observe", "redhat-ai-gateway-infra", "redhat-ods-applications"
SERVER = "https://api.example.test:6443"
TENANT = "nemo-guardrails"
APP = "models-as-a-service-oss-nemo"
GW = "tempo-nemo-gateway"


def provider():
    return {"metadata": {"name": p.PROVIDER, "namespace": p.TNS, "annotations": {"example": "keep"},
                         "uid": "one", "resourceVersion": "73"},
            "apiVersion": "trustyai.opendatahub.io/v1alpha1", "kind": "NemoGuardrails",
            "status": {"workloadNamespace": WNS, "phase": "Ready"},
            "spec": {"aiGatewayMode": True, "exposeRoute": False, "replicas": 1,
                     "nemoConfigs": [{"name": x, "configMaps": [p.BUILTIN+x], "default": i == 1}
                                     for i, x in enumerate(p.IDS)]}}


def change(obj, ops):
    obj = deepcopy(obj)
    for op in ops:
        steps = [s.replace("~1", "/") for s in op["path"][1:].split("/")]
        dest = obj
        for k in steps[:-1]:
            dest = dest[int(k) if isinstance(dest, list) else k]
        k = steps[-1]
        if op["op"] == "test":
            if dest[k] != op["value"]:
                raise ValueError("Conflict")
        elif op["op"] == "remove":
            del dest[int(k) if isinstance(dest, list) else k]
        elif k == "-":
            dest.append(op["value"])
        else:
            dest[k] = deepcopy(op["value"])
    return obj


def attachment(check):
    return [{"ref": {"name": "oss-checks"}, "checks": [check]}]


class Fake:
    server = SERVER

    def __init__(self):
        self.writes = []
        self.previews = []
        self.denied = None
        self.data = {}
        self.pod = {"metadata": {"name": "oss-nemo-test"}, "spec": {"volumes": [{"name": "api", "projected": {"sources": [
            {"configMap": {"name": "openshift-service-ca.crt", "items": [{"path": "service-ca.crt", "key": "service-ca.crt"}]}}]}}],
            "containers": [{"name": "nemo", "image": "example/nemo", "volumeMounts": [{"name": "api", "mountPath": p.ROOT}]}]},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        fields = {"env": {"type": "array"}, "nemoConfigs": {"items": {"properties": {"configMaps": {"type": "array"}}}}}
        schema = {"openAPIV3Schema": {"properties": {"spec": {"properties": fields}}}}
        for kind in (t.MONO, t.STACK, t.NEMO):
            self.put(t.CRD, kind, None, {"spec": {"versions": [{"name": "v1alpha1", "served": True, "schema": schema}]}})
        self.put("namespaces", NS, None, {"status": {"phase": "Active"}})
        self.put("storageclasses.storage.k8s.io", "fast", None, {"metadata": {"name": "fast", "annotations":
                 {"storageclass.kubernetes.io/is-default-class": "true"}}})
        self.put(t.NEMO, p.PROVIDER, p.TNS, provider())
        self.put(t.DSCI, "default-dsci", None, {"spec": {"applicationsNamespace": APPS}})
        for cfg in p.IDS:
            self.put("configmaps", p.BUILTIN+cfg, APPS, {"data": {"config.yml": "rails: {}"}})
        self.put(t.POL, "oss-checks", p.TNS, {"spec": {"provider": {"nemo": {"ref": {"name": p.PROVIDER}}},
                 "checks": [{"name": "pii", "configId": p.IDS[0], "phases": ["Input"]},
                            {"name": "prompt-injection", "configId": p.IDS[1], "phases": ["Input"]}]}})
        self.put(t.TEN, p.TNS, "ai-tenants", {"spec": {"guardrails": attachment("pii")}})
        for plan in ("free", "premium"):
            key = t.MODEL+"-"+plan
            self.put(t.SUB, key, p.TNS, {"metadata": {"name": key}, "status": {"phase": "Active"},
                     "spec": {"modelRefs": [{"name": t.MODEL, "namespace": "llm",
                                              "guardrails": attachment("prompt-injection") if plan == "premium" else []}]}})
        self.put(t.REF, t.MODEL, "llm", {"status": {"phase": "Ready", "resolvedTenantRef": p.TNS}})
        self.put("deployments.apps", APP, WNS, {"metadata": {"name": APP, "namespace": WNS, "generation": 4},
                 "status": {"observedGeneration": 4, "replicas": 1, "updatedReplicas": 1, "availableReplicas": 1},
                 "spec": {"selector": {"matchLabels": {"app": "oss-nemo"}}}})
        self.put("pods", "pod", WNS, self.pod)
        self.put("endpointslices.discovery.k8s.io", "slice", NS, {"endpoints": [{"conditions": {"ready": True}}]})
        self.put("services", GW, NS, {"metadata": {"name": GW, "namespace": NS}, "spec": {
            "ports": [{"name": "otlp-grpc", "port": 4317}]}})

    def put(self, kind, key, ns, v):
        self.data[kind, key, ns] = v

    def get(self, kind, key=None, ns=None, all_ns=False, optional=False, label=None):
        if not key:
            return [v for (k, n, a), v in self.data.items() if k == kind and (all_ns or ns == a)]
        value = self.data.get((kind, key, ns))
        if not optional and not value:
            raise ValueError("Missing " + kind)
        return value

    def call(self, args, data=None):
        dry = "--dry-run=server" in args
        if args[0] == "create":
            if data["kind"] == self.denied:
                raise ValueError("Admission denied")
            v = deepcopy(data)
            kind, key, ns = t.KINDS[v["kind"]], t.name(v), t.space(v)
        elif args[0] == "patch":
            kind, key, ns = t.NEMO, p.PROVIDER, p.TNS
            v = change(self.get(kind, key, ns), data)
        else:
            raise AssertionError("Unexpected call")
        if dry:
            self.previews.append((kind, key))
        else:
            self.writes.append((kind, key))
            self.put(kind, key, ns, v)
            if kind == t.NEMO:
                self.pod["spec"]["containers"][0]["env"] = v["spec"].get("env")
        return json.dumps(v)


class TestPipeline(unittest.TestCase):
    def test_roundtrip(self):
        before = provider()
        for with_env in (False, True):
            if with_env:
                before["spec"]["env"] = [{"name": "UNRELATED", "value": "hidden-value"}]
            ops = p.patch(before, NS)
            self.assertNotIn("hidden-value", json.dumps(ops))
            live = change(before, ops)
            self.assertEqual(p.patch(live, NS), [])
            self.assertEqual(change(live, p.patch(live, NS, rollback=True)), before)

    def test_drift(self):
        cr = provider()
        cr["spec"]["env"] = [{"name": "OTEL_SERVICE_NAME", "value": "other"}]
        with self.assertRaises(ValueError):
            p.patch(cr, NS)
        cr = provider()
        live = change(cr, p.patch(cr, NS))
        live["spec"]["env"][0]["value"] = "other"
        with self.assertRaises(ValueError):
            p.patch(live, NS, rollback=True)

    def test_stale(self):
        cr = provider()
        ops = p.patch(cr, NS)
        cr["metadata"]["resourceVersion"] = "999"
        with self.assertRaises(ValueError):
            change(cr, ops)

    def test_pipeline_settings(self):
        res = p.manifests(NS, "tempo.test.svc:8090", TENANT, WNS, {"app": "me"}, exporter="otlp")
        config = res[-1]["spec"]["config"]
        self.assertEqual(list(config["service"]["pipelines"]), ["traces"])
        self.assertIn("tls", config["receivers"]["otlp"]["protocols"]["grpc"])
        self.assertFalse(config["exporters"]["otlp/tempo"]["tls"]["insecure"])
        self.assertEqual(config["processors"]["transform/privacy"]["error_mode"], "propagate")
        self.assertEqual(p.environment(NS)["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"], "false")
        self.assertIn("enable_content_capture: false", p.OVERLAY)
        self.assertNotIn("debug", str(res))

    def launch(self, fake, args, rc=0):
        buf = io.StringIO()
        with patch.object(t, "Client", return_value=fake), redirect_stdout(buf), redirect_stderr(buf):
            code = t.main(args.split())
        self.assertEqual(code, rc, buf.getvalue())
        return buf.getvalue()

    def test_full_demo(self):
        f = Fake()
        write = " --apply --server " + SERVER
        self.launch(f, "check", 2)
        self.launch(f, "backend --lab")
        self.assertEqual(f.writes, [])
        self.launch(f, "backend --lab" + write)
        self.launch(f, "pipeline" + write)
        self.launch(f, "enable")
        self.assertNotIn((t.NEMO, p.PROVIDER), f.writes)
        self.launch(f, "enable" + write)
        self.assertIn("Trace ingestion", self.launch(f, "verify"))
        n = len(f.writes)
        self.launch(f, "pipeline" + write)
        self.launch(f, "enable" + write)
        self.assertEqual(len(f.writes), n)
        self.launch(f, "rollback" + write)
        self.assertEqual(f.get(t.NEMO, p.PROVIDER, p.TNS), provider())
        self.assertFalse({t.POL, t.SUB, t.TEN, t.REF} & {k for k, v in f.writes})

    def test_tls(self):
        f = Fake()
        with patch.object(f, "call", return_value="verified") as run:
            self.assertIn("TLS and HTTP/2", self.launch(f, "tls"))
            argv = run.call_args[0][0]
            self.assertEqual(argv[0], "exec")
            self.assertEqual(argv[-2:], ["oss-nemo-otlp.nemo-observe.svc", p.CA])
            compile(argv[-3], "<tls-probe>", "exec")
        self.assertFalse(f.writes)

    def test_missing_schema(self):
        f = Fake()
        fields = f.get(t.CRD, t.NEMO)["spec"]["versions"][0]["schema"]
        fields["openAPIV3Schema"]["properties"]["spec"]["properties"]["env"] = {"type": "object"}
        self.assertIn("spec.env", self.launch(f, "pipeline", 1))
        self.assertFalse(f.writes)

    def test_partial_denial(self):
        f = Fake()
        f.denied = "UIPlugin"
        self.launch(f, "backend --lab --apply --server " + SERVER, 1)
        self.assertEqual(f.writes, [])

    def test_missing_ca(self):
        f = Fake()
        f.pod["spec"]["volumes"] = []
        self.assertIn("No standard service CA", self.launch(f, "check", 2))

    def test_binding_drift(self):
        f = Fake()
        f.get(t.TEN, p.TNS, "ai-tenants")["spec"]["guardrails"] = []
        self.assertIn("tenant-level", self.launch(f, "pipeline", 1))

    def test_autoinjected(self):
        f = Fake()
        f.pod["spec"]["containers"][0]["env"] = [{"name": "OTEL_SDK_DISABLED", "value": "true"}]
        self.assertIn("conflicting runtime", self.launch(f, "check", 2))

    def test_bad_projection(self):
        f = Fake()
        f.pod["spec"]["volumes"][0]["projected"]["sources"][0]["configMap"]["items"][0]["key"] = "wrong"
        self.assertIn("No standard service CA", self.launch(f, "check", 2))

    def test_inheritance(self):
        f = Fake()
        f.put(t.MTC, "default-tenant", p.TNS, {"spec": {"guardrails": attachment("prompt-injection")}})
        self.assertIn("tenant-level", self.launch(f, "check", 2))
        f = Fake()
        f.get(t.SUB, "gpt-oss-20b-free", p.TNS)["spec"]["guardrails"] = [{"ref": {"name": "oss-checks"}}]
        self.assertIn("Prompt-injection attachment", self.launch(f, "check", 2))

    def test_conflict(self):
        f = Fake()
        f.get("configmaps", p.BUILTIN+p.IDS[1], APPS)["data"]["config.yml"] = "tracing:\n  enabled: true"
        self.assertIn("Existing tracing", self.launch(f, "check", 2))

    def test_no_apply_on_check(self):
        with patch.object(t, "oc") as oc, redirect_stderr(io.StringIO()):
            self.assertEqual(t.main(["check", "--apply", "--server", SERVER]), 1)
            self.assertFalse(oc.called)


if __name__ == "__main__":
    unittest.main()
