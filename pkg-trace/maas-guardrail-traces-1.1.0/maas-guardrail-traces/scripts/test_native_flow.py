"""Simulated four-stage workflow with real YAML edits, denied writes and reversible object guards."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from importlib.util import find_spec
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import native as n

SERVER = "https://api.example.test:6443"
SECRET = "private-value-for-leak-test"


def fixture():
    target = "otlp/tempo"
    groups = [{"context": "resource", "statements": ["preserve"]},
              {"context": "scope", "statements": ["preserve"]},
              {"context": "span", "statements": ["before", n.BASE, "after"]},
              {"context": "spanevent", "statements": n.HIDE.copy()}]
    cfg = {"service": {"pipelines": {"traces": {"processors": ["memory_limiter","transform/privacy","batch"],
          "receivers": ["otlp"], "exporters": [target]}}},
           "processors": {"transform/privacy": {"error_mode": "propagate", "trace_statements": groups}},
           "exporters": {target: {"headers":{"X-Scope-OrgID":"nemo-guardrails"},
                  "auth":{"authenticator":"bearertokenauth"}, "tls":{"ca_file":"/trust/bundle.pem"},
                  "endpoint":"tempo-nemo-gateway.nemo-observe.svc:4317"}}}
    env = {"OTEL_SERVICE_NAME":"oss-nemo", "OTEL_TRACES_EXPORTER":"otlp",
           "OTEL_EXPORTER_OTLP_ENDPOINT":"https://oss-nemo-otlp.nemo-observe.svc:4317",
           "OTEL_EXPORTER_OTLP_PROTOCOL":"grpc","OTEL_EXPORTER_OTLP_CERTIFICATE":"/trust/bundle.pem",
           "PRIVATE":SECRET, n.ENV:"false"}
    spec = {"aiGatewayMode":True, "env":[dict(name=k, value=v) for k,v in env.items()],
            "nemoConfigs":[{"name":"default-pii","configMaps":["oss-default-pii"]},
                           {"name":"default-injection","configMaps":[n.CATALOG+"default-injection"]}]}
    def resource(name, payload):
        return {"metadata":{"uid":name, "resourceVersion":"12"}, "spec":payload}
    return {n.NEMO:resource("provider",spec), n.COL:resource("collector",{"config":cfg}),
            ("configmaps",n.NS,"oss-default-pii"):{"data":{"config.yml":"rails: {}\n", "x.co":SECRET}},
            ("configmaps","redhat-ods-applications",n.CATALOG+"default-injection"):
            {"data":{"config.yaml":"tracing:\n  enabled: true\n  enable_content_capture: false\n  adapters:\n    - name: OpenTelemetry\n"}}}


class Fake:
    server = SERVER

    def __init__(self):
        self.data = fixture()
        self.fail = False

    def get(self, *target, optional=False):
        return deepcopy(self.data.get(target) if optional else self.data[target])

    def run(self,*args,stdin):
        assert args[0]=="create"
        doc=json.loads(stdin)
        if "--dry-run=server" not in args:
            self.data["configmaps",n.NS,doc["metadata"]["name"]]=doc
        return json.dumps(doc)

    def patch(self,target,ops,dry):
        result=self.get(*target)
        for op in ops:
            parent=result
            parts=op["path"].replace("~1","@").split("/")[1:]
            for key in parts[:-1]:
                parent=parent[int(key) if isinstance(parent,list) else key.replace("@","/")]
            key=parts[-1]
            if isinstance(parent,list):
                key=int(key)
            if op["op"]=="test":
                assert parent[key]==op["value"]
            else:
                assert op["op"]=="replace"
                parent[key]=deepcopy(op["value"])
        if not dry:
            if self.fail and target==n.COL:
                raise n.Stop("denied")
            self.data[target]=result
        return result


@unittest.skipUnless(find_spec("yaml"),"Optional PyYAML missing")
class Flow(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.record=Path(d.name)/"undo.json"
        self.api=Fake()
        self.before=deepcopy(self.api.data)

    def run_cli(self, mode, *extra, want=0):
        command=[mode,"--server",SERVER]
        if mode!="disable":
            command+=["--lab-only"]
        if mode!="prepare":
            command+=["--state",str(self.record)]
        out=StringIO()
        with patch.object(n,"Cluster",return_value=self.api), redirect_stdout(out),redirect_stderr(out):
            status=n.main(command+list(extra))
        self.assertNotIn(SECRET,out.getvalue())
        self.assertEqual(status,want,out.getvalue())
        return out.getvalue()

    def apply(self, mode, want=0):
        snap=deepcopy(self.api.data)
        code=self.run_cli(mode).split()[-1]
        self.assertEqual(snap,self.api.data)
        self.run_cli(mode,"--apply","--confirm",code,want=want)

    def restored(self):
        for k in self.before:
            self.assertEqual(self.before[k],self.api.data[k])

    def test_workflow(self):
        self.apply("prepare")
        self.restored()
        self.apply("enable")
        self.assertTrue(n.collector(self.api.data[n.COL]["spec"])[-1])
        self.assertNotIn(SECRET,self.record.read_text())
        self.assertEqual(self.record.stat().st_mode & 0o077,0)
        self.apply("disable")
        self.restored()

    def test_partial_failure(self):
        self.apply("prepare")
        self.api.fail=True
        self.apply("enable",want=1)
        self.restored()

    def test_stop_on_conflict(self):
        self.apply("prepare")
        self.run_cli("enable","--apply","--confirm","bad",want=1)
        self.assertFalse(self.record.exists())
        self.apply("enable")
        self.api.data[n.NEMO]["spec"]["other"]=True
        self.run_cli("disable",want=1)
        token=self.run_cli("disable","--collector-only").split()[-1]
        self.run_cli("disable","--collector-only","--apply","--confirm",token)
        self.assertEqual(self.api.data[n.COL],self.before[n.COL])
        self.assertTrue(self.api.data[n.NEMO]["spec"]["other"])


if __name__=="__main__":
    unittest.main()
