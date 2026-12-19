"""Offline cases for the dashboard checker and guarded mutations. No oc binary needed."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sp = importlib.util.spec_from_file_location("usage", Path(__file__).with_name("maas-usage.py"))
u = importlib.util.module_from_spec(sp)
sp.loader.exec_module(u)
NS = "observability-lab"
SERVER = "https://api.test.example:6443"


def obj(name, condition=None, **spec):
    o = dict(apiVersion="test/v1", metadata=dict(name=name, uid="resource-uid", resourceVersion="26"),
             spec=spec, status=dict(phase="Active"))
    if condition:
        o["status"]["conditions"] = [{"type": condition, "status": "True"}]
    return o


def schema(fields):
    return {"properties": fields}


def crd(name, props):
    s = schema({"spec": schema(props)})
    return obj(name, "Established", versions=[dict(served=True, name="v1", schema=dict(openAPIV3Schema=s))])


def state():
    dsci = obj("one", "MonitoringReady", monitoring={"namespace": NS, "managementState": "Managed",
               "metrics": {"keep": True}, "usageLogs": {"storage": {"type": "s3", "secretName": "usage-s3"}}})
    services = [u.PROXY, u.COL + "-headless"]
    slices = []
    for i in services:
        ep = obj("slice-" + i)
        ep["metadata"]["labels"] = {"kubernetes.io/service-name": i}
        ep["endpoints"] = [{"conditions": {"ready": True}}]
        slices.append(ep)
    storage = schema({"type": {"enum": ["s3"]}, "secretName": {}, "storageClassName": {}, "credentialMode": {}})
    logs = schema({"storage": storage, "size": {"enum": ["1x.demo"]}})
    tel = schema({"enabled": {}, "logs": schema({"captureOrganization": {}, "captureUser": {}})})
    return {u.DSCI: [dsci], u.MON: [], u.CFG: [obj("default", usageLogging=False)],
            u.PDS: [obj(k, config={"plugin": {"kind": "LokiDatasource"}}) for _, k, _ in u.PAIRS],
            u.PDB: [obj(b, config={"datasource": {"name": k}}) for _, k, b in u.PAIRS],
            u.LOKI: [obj(u.STACK, "Ready")], u.OTEL: [obj(u.COL)], "services": [obj(s) for s in services],
            "endpointslices.discovery.k8s.io": slices, "persistentvolumeclaims": [],
            u.TEN: [obj(u.TNAME, telemetry={"enabled": True})], "namespaces": [obj(NS)], u.SC: [obj("fast")],
            u.CRD: [crd(u.DSCI, {"monitoring": schema({"usageLogs": logs})}), crd(u.TEN, {"telemetry": tel}),
                    crd(u.CFG, {"usageLogging": {}})] + [obj(k, "Established") for k in (u.PDS, u.PDB, u.LOKI, u.OTEL)]}


class Offline(unittest.TestCase):
    def setUp(self):
        self.db = state()
        self.mon = self.db[u.DSCI][0]["spec"]["monitoring"]
        self.calls = []
        self.patches = []
        self.storage_args = "enable-storage --secret usage-s3 --storage-class fast"
        self.keys = u.NEEDED.copy()
        self.prune = False
        self.insecure = False
        self.deny = False

    def fake(self, args, payload=None):
        a = [x for x in args if not x.startswith("--")]
        self.calls.append(a)
        if a[0] == "whoami":
            return SERVER
        if a[:2] == ["config", "current-context"]:
            return "test"
        if a[:2] == ["config", "view"]:
            return str(self.insecure).lower()
        if a[:2] == ["auth", "can-i"]:
            return "no" if self.deny else "yes"
        if a[0] == "get":
            resource = a[1]
            if resource == "deployments.apps":
                return "ns maas-controller 1 1"
            if resource == "secret":
                self.assertTrue(a[-1].startswith("go-template="))
                self.assertEqual(a[4], NS)
                return "\n".join(self.keys)
            items = self.db[resource]
            if items is None:
                raise u.Stop("RBAC denied")
            if resource in (u.PDS, u.PDB, u.LOKI, u.OTEL, "services", "persistentvolumeclaims",
                            "endpointslices.discovery.k8s.io"):
                self.assertEqual(a[a.index("-n")+1], NS)
            if a[2].startswith("-"):
                return json.dumps({"items": items})
            return next((json.dumps(o) for o in items if u.name(o) == a[2]), "")
        self.assertEqual(a[0], "patch")
        self.assertIn("--patch-file=/dev/stdin", args)
        ops = json.loads(payload)
        self.patches.append(("--dry-run=server" in args, a[1], ops))
        result = copy.deepcopy(self.db[a[1]][0])
        for op in ops:
            target = result
            parts = op["path"].strip("/").split("/")
            for key in parts[:-1]:
                target = target[key]
            if op["op"] == "test":
                self.assertEqual(target[parts[-1]], op["value"])
            elif not self.prune or op["value"] == {}:
                target[parts[-1]] = op["value"]
        return json.dumps(result)

    def check(self, args="", code=0, word=None):
        buf = io.StringIO()
        with patch.object(u, "run", self.fake), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = u.main(args.split())
        output = buf.getvalue()
        self.assertEqual(rc, code, output)
        if word:
            self.assertIn(word, output)
        return output

    def test_readonly(self):
        self.check(word="ready endpoints=1")
        self.assertTrue(all(x[0] in ("get", "config", "whoami") and "secret" not in x for x in self.calls))

    def test_screenshot(self):
        self.db[u.PDS].pop(0)
        self.check(code=2, word="missing PersesDatasource observability-lab/usage-logs-all")

    def test_denied(self):
        self.db[u.PDS] = None
        self.assertNotIn("missing PersesDatasource", self.check(code=3, word="RBAC denied"))

    def test_wrong_reference(self):
        self.db[u.PDB][0]["spec"] = {"config": {"name": "other"}}
        self.check(code=2, word="reference to usage-logs-all not confirmed")

    def test_unknown(self):
        self.db[u.PDS][0]["status"]["conditions"] = [dict(type="Ready", status="Unknown")]
        self.check(code=2, word="usage-logs-all has an unready condition")

    def test_bad_plugin(self):
        self.db[u.PDS][0]["spec"]["config"]["plugin"]["kind"] = "PrometheusDatasource"
        self.check(code=2, word="unexpected plugin")

    def test_secret_missing_field(self):
        self.keys.remove("access_key_secret")
        self.check("check --check-secret", 2, "access_key_secret")
        del self.mon["usageLogs"]
        self.db[u.LOKI] = []
        self.check(self.storage_args, 1, "access_key_secret")
        self.assertFalse(self.patches)

    def test_clash(self):
        self.check(self.storage_args, 1, "No replacement")
        self.mon["usageLogs"] = {"exporters": {"otlp": {}}}
        self.check(self.storage_args, 1, "Forwarding")
        self.mon["usageLogs"] = {}
        self.mon["logs"] = {"storage": {"type": "s3"}}
        self.check(self.storage_args, 1, "Forwarding")
        self.assertFalse(self.patches)

    def test_stack_exists(self):
        del self.mon["usageLogs"]
        self.check(self.storage_args, 1, "Existing usage LokiStack")

    def test_schema(self):
        del self.mon["usageLogs"]
        self.db[u.CRD][0]["spec"]["versions"][0]["served"] = False
        self.check(self.storage_args, 1, "API version")
        self.assertFalse(self.patches)

    def test_dry_run(self):
        del self.mon["usageLogs"]
        self.db[u.LOKI] = []
        self.check(self.storage_args + " --size 1x.demo", word="Server dry run passed")
        self.assertEqual(len(self.patches), 1)
        dry, kind, ops = self.patches[0]
        self.assertTrue(dry and kind == u.DSCI)
        self.assertEqual([op["path"] for op in ops[:2]], ["/metadata/uid", "/metadata/resourceVersion"])
        self.assertTrue(all(x["path"].startswith("/spec/monitoring/usageLogs") for x in ops[2:]))
        self.assertTrue(self.mon["metrics"]["keep"])

    def test_server(self):
        self.check("enable-storage --apply", 1, "Writes require")
        self.check("disable-legacy --apply --server https://wrong.example", 1, "Wrong API server")
        self.insecure = True
        self.check("check", 1, "trusted CA")
        self.assertFalse(self.patches)

    def test_legacy(self):
        self.db[u.CFG][0]["spec"]["usageLogging"] = True
        self.check("check", 2, "disable-legacy")
        self.check(self.storage_args, 1, "legacy migration")
        self.check("disable-legacy", word="Server dry run passed")
        self.assertEqual(self.patches[0][2][2:], [dict(op="add", path="/spec/usageLogging", value=False)])

    def test_privacy(self):
        self.db[u.TEN][0]["spec"]["telemetry"] = {"enabled": False, "logs": {"captureUser": False}}
        self.check("enable-telemetry", word="Server dry run passed")
        self.assertEqual([op["path"] for op in self.patches[0][2][2:]], ["/spec/telemetry/enabled"])
        self.check("enable-telemetry --capture-user", word="Privacy review")
        self.assertTrue(self.patches[1][2][-1]["value"])

    def test_rbac(self):
        self.deny = True
        self.check("enable-telemetry --capture-organization", 1, "patch permission")
        self.assertFalse(self.patches)

    def test_pruning(self):
        self.prune = True
        self.check("enable-telemetry --capture-user --apply --server " + SERVER, 1, "pruned")
        self.assertEqual([x[0] for x in self.patches], [True])

    def test_failed_proxy(self):
        self.db["endpointslices.discovery.k8s.io"][0]["endpoints"][0]["conditions"]["ready"] = False
        self.check(code=2, word="usage-logs-tenancy-proxy ready endpoints=0")

    def test_isolation(self):
        self.db[u.PDB][1]["spec"]["config"]["wrong"] = "usage-logs-all"
        self.check(code=2, word="Stop user testing")

    def test_no_config_visibility(self):
        self.db[u.CFG] = None
        result = self.check(code=3, word="Cannot select the correct stack")
        self.assertNotIn("Legacy usageLogging is off", result)

    def test_storage_missing_monitoring(self):
        self.mon["managementState"] = "Removed"
        self.check(self.storage_args, 1, "Monitoring must be Managed")
        self.assertFalse(self.patches)

    def test_receipt(self):
        here = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                self.check("enable-telemetry --capture-organization --apply --server " + SERVER, word="accepted")
                self.assertEqual([x[0] for x in self.patches], [True, False])
                self.assertEqual(self.patches[0][2], self.patches[1][2])
                f, = Path(".").glob("*.json")
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("captureUser", f.read_text())
            finally:
                os.chdir(here)


if __name__ == "__main__":
    unittest.main()
