"""Offline tests. No OpenShift credentials, gRPC network or SDK installation required."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
import sys
import time
import unittest
from unittest.mock import MagicMock, Mock, patch, call

import client_span as c
import probe


def row(case="injection", **overrides):
    now = time.time_ns()
    item = dict(plan="premium", case=case, trace_id="ab" * 16, parent_id="cd" * 8,
                start_ns=now - 200000, end_ns=now - 100000, http=403, signal="injection block signal",
                prompt_sha256=hashlib.sha256(dict(probe.CASES)[case].encode()).hexdigest())
    return dict(item, **overrides)


def resources():
    owner = dict(kind="TempoMonolithic", apiVersion=c.API, name=c.NAME, uid="id", controller=True)
    tenant = dict(tenantName=c.TENANT, tenantId="id")
    instance = dict(kind="TempoMonolithic", apiVersion=c.API,
                    metadata=dict(namespace=c.TEMPO_NS, name=c.NAME, uid="id"),
                    spec=dict(multitenancy=dict(enabled=True, mode="openshift", authentication=[tenant]),
                              ingestion=dict(otlp=dict(grpc=dict(enabled=True)))))
    svc = dict(kind="Service", metadata=dict(namespace=c.TEMPO_NS, name=c.SERVICE, ownerReferences=[owner]),
               spec=dict(selector={"app": "tempo"}, ports=[dict(name="grpc-public", port=4317)]))
    return instance, svc


class Request:
    def __init__(self):
        self.resource_spans = Mock()

    def SerializeToString(self):
        return b""


class Client(unittest.TestCase):
    def test_preview_and_arguments(self):
        ledger = dict(version=1, rows=[row()])
        out = io.StringIO()
        with patch.object(c, "load_file", return_value=ledger), patch.object(c, "publish") as live, \
                redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(c.main(["--run", "probe"]), 0)
            for extra in (["--publish"], ["--server", "https://api"], ["--prompt", "HIDDEN"],
                          ["--server", "http://api", "--publish"]):
                self.assertEqual(c.main(["--run", "probe"] + extra), 1)
            live.assert_not_called()
        self.assertIn(dict(probe.CASES)["injection"], out.getvalue())
        self.assertNotIn(probe.SYSTEM, out.getvalue())
        self.assertNotIn("HIDDEN", out.getvalue())

    def test_untrusted_incomplete_or_stale(self):
        legacy = row()
        del legacy["prompt_sha256"]
        for item in (legacy, row(prompt_sha256="a" * 64), row(prompt="text"), row(authorization="key"),
                     row(plan="private"), row(case="safe", signal="text"), row(http=0)):
            with self.assertRaises(c.Stop), redirect_stdout(io.StringIO()):
                c.completed(dict(version=1, rows=[item]))
        first = row()
        interrupted = row(case="pii", http=0, signal="request interrupted", trace_id="ef" * 16,
                          start_ns=first["end_ns"] + 1, end_ns=first["end_ns"] + 2)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(c.completed(dict(version=1, rows=[first, interrupted])), [first])
        with patch.object(c, "Cluster") as cluster:
            for item in (row(start_ns=1, end_ns=2), row(end_ns=time.time_ns() + 10**10)):
                with self.assertRaises(c.Stop):
                    c.publish("https://api", [item])
            cluster.assert_not_called()

    def test_only_recorded_client_fields(self):
        for case, prompt in probe.CASES:
            r = row(case)
            req = Request()
            group = req.resource_spans.add.return_value
            add = group.scope_spans.add.return_value.spans.add
            attrs = add.return_value.attributes.add
            values = [Mock() for _ in range(4)]
            attrs.side_effect = values
            c.populate(req, [r], 3)
            group.resource.attributes.add.assert_called_once_with(key="service.name")
            self.assertEqual(group.resource.attributes.add.return_value.value.string_value, "maas-guardrail-demo")
            add.assert_called_once_with(trace_id=bytes.fromhex(r["trace_id"]), span_id=bytes.fromhex(r["parent_id"]),
                                        name="maas.chat", kind=3, start_time_unix_nano=r["start_ns"],
                                        end_time_unix_nano=r["end_ns"])
            self.assertEqual(attrs.call_args_list, [call(key=k) for k in
                             ("demo.prompt", "demo.plan", "demo.case", "http.response.status_code")])
            self.assertEqual([v.value.string_value for v in values[:3]], [prompt, "premium", case])
            self.assertEqual(values[3].value.int_value, 403)

    def test_gateway_ownership_and_tenancy(self):
        instance, service = resources()
        self.assertEqual(c.gateway_port(instance, service), 4317)
        service["spec"]["ports"][0]["port"] = 8090
        self.assertEqual(c.gateway_port(instance, service), 8090)
        for change in (lambda m, s: m["metadata"].update(uid="other"),
                       lambda m, s: s["metadata"].update(ownerReferences=[]),
                       lambda m, s: s["spec"].update(externalName="outside"),
                       lambda m, s: s["spec"]["ports"].append(dict(port=8090)),
                       lambda m, s: m["spec"]["multitenancy"].update(mode="static"),
                       lambda m, s: m["spec"]["multitenancy"]["authentication"][0].update(tenantId=""),
                       lambda m, s: m["spec"]["multitenancy"]["authentication"].append(
                           dict(tenantName="other", tenantId="id"))):
            m, s = resources()
            change(m, s)
            with self.assertRaises(c.Stop):
                c.gateway_port(m, s)

    def test_otlp_target_tls_credentials_and_partial_failure(self):
        grpc = MagicMock(FutureTimeoutError=TimeoutError, RpcError=RuntimeError)
        channel = grpc.secure_channel.return_value.__enter__.return_value
        export = channel.unary_unary.return_value
        export.return_value.partial_success = Mock(rejected_spans=0, error_message="")
        cluster = Mock()
        cluster.run.return_value = "PRIVATE"
        cert = "-----BEGIN CERTIFICATE-----"
        cluster.get.side_effect = [*resources(), {"data": {"service-ca.crt": cert}}]
        modules = {"grpc": grpc,
                   "opentelemetry.proto.collector.trace.v1.trace_service_pb2": Mock(ExportTraceServiceRequest=Request),
                   "opentelemetry.proto.trace.v1.trace_pb2": Mock()}
        with patch.dict(sys.modules, modules), patch.object(c, "Cluster", return_value=cluster), \
                patch.object(c, "forward", return_value=nullcontext(12345)) as forward, \
                patch.object(c.resource, "setrlimit"), patch.dict(c.os.environ, {}, clear=True):
            c.publish("https://api", [row()])
            forward.assert_called_once_with(cluster, 4317, "nemo-observe", "tempo-nemo-gateway")
        grpc.ssl_channel_credentials.assert_called_once_with(root_certificates=cert.encode())
        args, kwargs = grpc.secure_channel.call_args
        self.assertEqual(args[0], "ipv4:127.0.0.1:12345")
        options = dict(kwargs["options"])
        self.assertEqual(options["grpc.ssl_target_name_override"], "tempo-nemo-gateway.nemo-observe.svc")
        self.assertEqual(options["grpc.enable_http_proxy"], 0)
        self.assertEqual(options["grpc.enable_retries"], 0)
        cluster.run.assert_called_once_with("whoami", "-t")
        grpc.access_token_call_credentials.assert_called_once_with("PRIVATE")
        self.assertEqual(channel.unary_unary.call_args.args[0], c.METHOD)
        export.assert_called_once()
        self.assertEqual(export.call_args.kwargs["metadata"], (("x-scope-orgid", "nemo-guardrails"),))
        self.assertIs(export.call_args.kwargs["credentials"], grpc.access_token_call_credentials.return_value)
        export.return_value.partial_success = Mock(rejected_spans=1, error_message="PRIVATE")
        with self.assertRaises(c.Stop) as err:
            c.send(cluster, 12345, cert, grpc, Request(), Mock(), [row()])
        self.assertNotIn("PRIVATE", str(err.exception))
        self.assertEqual(export.call_count, 2)
        grpc.channel_ready_future.return_value.result.side_effect = TimeoutError("PRIVATE")
        cluster.run.reset_mock()
        with self.assertRaises(c.Stop):
            c.send(cluster, 12345, cert, grpc, Request(), Mock(), [row()])
        cluster.run.assert_not_called()
        self.assertEqual(export.call_count, 2)


if __name__ == "__main__":
    unittest.main()
