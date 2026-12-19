#!/usr/bin/env python3
"""Preview the fixed synthetic user prompts or publish recorded CLIENT spans to the NeMo Tempo tenant."""
import argparse
import hashlib
import os
import re
import resource
import sys
import time

from cluster import Cluster, Stop, need
from probe import CASES
from verify import NAME, TEMPO_NS, TENANT, forward, load_file, validate

PROMPTS = dict(CASES)
SERVICE = "tempo-nemo-gateway"
DNS = SERVICE + "." + TEMPO_NS + ".svc"
API = "tempo.grafana.com/v1alpha1"
APP = "maas-guardrail-demo"
METHOD = "/opentelemetry.proto.collector.trace.v1.TraceService/Export"


def completed(doc):
    """Digest checks detect prompt changes. Use only a trusted, unmodified local run."""
    rows = validate(doc)
    seen = set()
    for row in rows:
        pair = row["plan"], row["case"]
        need(pair not in seen, "Repeated case and plan. Use a single probe run.")
        seen.add(pair)
        digest = hashlib.sha256(PROMPTS[row["case"]].encode("utf-8")).hexdigest()
        need(row.get("prompt_sha256") == digest, "Missing or different prompt digest. Run the current probe.")
    ready = [r for r in rows if r["http"] > 0]
    if len(rows) > len(ready):
        print("Skipped requests without an HTTP response", len(rows) - len(ready))
    need(ready, "No completed HTTP requests to publish.")
    return ready


def recent(rows):
    now = time.time_ns()
    need(now - 3600_000_000_000 < rows[0]["start_ns"] <= rows[-1]["end_ns"] <= now,
         "Publish only a run from the past hour. Check the local clock.")


def gateway_port(instance, service):
    meta = instance["metadata"]
    need(instance["kind"] == "TempoMonolithic" and instance["apiVersion"] == API and meta.get("uid")
         and meta["namespace"] == TEMPO_NS and meta["name"] == NAME and not meta.get("deletionTimestamp"),
         "Expected the active nemo TempoMonolithic.")
    spec = instance["spec"]
    mt = spec["multitenancy"]
    need(mt.get("enabled") is True and mt.get("mode") == "openshift"
         and spec["ingestion"]["otlp"]["grpc"].get("enabled") is True,
         "Check OpenShift multitenancy and OTLP gRPC ingestion.")
    tenants = mt["authentication"]
    ids = [t.get("tenantId") for t in tenants if t.get("tenantName") == TENANT]
    need(len(ids) == 1 and isinstance(ids[0], str) and ids[0].strip()
         and sum(t.get("tenantId") == ids[0] for t in tenants) == 1,
         "Check the unique nemo-guardrails tenant name and ID.")
    sm, ss = service["metadata"], service["spec"]
    owners = [o for o in sm.get("ownerReferences", []) if o.get("controller") is True]
    need(service["kind"] == "Service" and sm["namespace"] == TEMPO_NS and sm["name"] == SERVICE
         and not sm.get("deletionTimestamp") and len(owners) == 1
         and owners[0].get("kind") == "TempoMonolithic" and owners[0].get("apiVersion") == API
         and owners[0].get("name") == NAME and owners[0].get("uid") == meta["uid"]
         and ss.get("type", "ClusterIP") == "ClusterIP" and ss.get("selector") and not ss.get("externalName"),
         "Expected the internal gateway Service controlled by this TempoMonolithic.")
    ports = [p["port"] for p in ss["ports"] if p.get("protocol", "TCP") == "TCP"
             and p.get("port") in (4317, 8090)
             and p.get("name") in (None, "grpc-public", "otlp-grpc", "grpc", "grpc-otlp")]
    need(len(ports) == 1, "Expected one public gRPC gateway Service port, 4317 or 8090.")
    return ports[0]


def populate(request, rows, kind):
    """Reconstruct the actual sampled sender, without creating any downstream spans."""
    group = request.resource_spans.add()
    group.resource.attributes.add(key="service.name").value.string_value = APP
    scope = group.scope_spans.add()
    scope.scope.name = "maas.probe"
    for r in rows:
        span = scope.spans.add(trace_id=bytes.fromhex(r["trace_id"]), span_id=bytes.fromhex(r["parent_id"]),
                               name="maas.chat", kind=kind, start_time_unix_nano=r["start_ns"],
                               end_time_unix_nano=r["end_ns"])
        if hasattr(span, "flags"):
            span.flags = 1  # W3C sampled flag from probe.py
        for key, value in (("demo.prompt", PROMPTS[r["case"]]), ("demo.plan", r["plan"]), ("demo.case", r["case"])):
            span.attributes.add(key=key).value.string_value = value
        span.attributes.add(key="http.response.status_code").value.int_value = r["http"]
    return request


def send(cluster, local, ca, grpc, request, response_type, rows):
    # Numeric resolver only. The DNS identity used for TLS and :authority is fixed.
    options = (("grpc.ssl_target_name_override", DNS), ("grpc.default_authority", DNS),
               ("grpc.enable_http_proxy", 0), ("grpc.enable_retries", 0),
               ("grpc.max_receive_message_length", 65536))
    need(isinstance(ca, str) and "-----BEGIN CERTIFICATE-----" in ca, "Check the OpenShift service CA.")
    tls = grpc.ssl_channel_credentials(root_certificates=ca.encode("ascii"))
    with grpc.secure_channel(f"ipv4:127.0.0.1:{local}", tls, options=options) as channel:
        try:
            grpc.channel_ready_future(channel).result(timeout=15)
        except grpc.FutureTimeoutError:
            raise Stop("Gateway TLS connection failed. Verify the service CA, DNS identity and forwarding.") from None
        token = cluster.run("whoami", "-t")
        need(re.fullmatch(r"[!-~]{1,16384}", token), "No usable current oc bearer token.")
        export = channel.unary_unary(METHOD, request_serializer=type(request).SerializeToString,
                                     response_deserializer=response_type.FromString)
        recent(rows)
        try:
            reply = export(request, timeout=20, credentials=grpc.access_token_call_credentials(token),
                           metadata=(("x-scope-orgid", TENANT),))
        except grpc.RpcError as exc:
            if exc.code() in (grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.UNAUTHENTICATED):
                raise Stop("Gateway denied export. Check existing login and tenant write access.") from None
            raise Stop("Export unconfirmed. Check Tempo before retrying.") from None
        result = reply.partial_success
        need(result.rejected_spans == 0 and not result.error_message,
             "Gateway reported rejected spans or a warning. Inspect Tempo before retrying.")


def publish(server, rows):
    recent(rows)
    need(not any(os.environ.get(key) for key in ("GRPC_TRACE", "GRPC_VERBOSITY", "SSLKEYLOGFILE")),
         "Disable gRPC diagnostic logging and TLS key logging before publishing.")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        import grpc
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest, ExportTraceServiceResponse)
        from opentelemetry.proto.trace.v1.trace_pb2 import Span
    except ImportError:
        raise Stop("Install grpcio and opentelemetry-proto in a trusted Python environment.") from None
    request = populate(ExportTraceServiceRequest(), rows, Span.SPAN_KIND_CLIENT)
    cluster = Cluster(server)
    instance = cluster.get("tempomonolithics.tempo.grafana.com", TEMPO_NS, NAME)
    port = gateway_port(instance, cluster.get("services", TEMPO_NS, SERVICE))
    ca = cluster.get("configmaps", TEMPO_NS, "openshift-service-ca.crt")["data"]["service-ca.crt"]
    with forward(cluster, port, TEMPO_NS, SERVICE) as local:
        send(cluster, local, ca, grpc, request, ExportTraceServiceResponse, rows)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Stop("Invalid arguments. See --help. Do not supply credentials.")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run", required=True, help="Trusted local ledger created by the current probe.py")
    parser.add_argument("--server", help="Exact trusted HTTPS oc API URL, required with --publish")
    parser.add_argument("--publish", action="store_true", help="Store synthetic prompts in Tempo as the current oc user")
    try:
        args = parser.parse_args(argv)
        need(args.publish == bool(args.server) and (args.server is None or args.server.startswith("https://")),
             "Use --publish and --server https://API together, or omit both for offline preview.")
        rows = completed(load_file(args.run, 32768))
        print(APP, "maas.chat CLIENT spans", len(rows), "for", TEMPO_NS, NAME, TENANT)
        if not args.publish:
            print("Offline preview. These fixed synthetic user prompts will be visible to tenant readers.")
            for row in rows:
                print(row["plan"], row["case"], "HTTP", row["http"], "demo.prompt", PROMPTS[row["case"]])
            return 0
        publish(args.server, rows)
        print("Gateway acknowledged export. Verify in Tempo. Client spans alone cannot prove guardrail execution.")
        return 0
    except Stop as exc:
        print("Stopped.", exc, file=sys.stderr)
    except (KeyboardInterrupt, Exception):
        print("Stopped. Check ledger, dependencies and gateway. Verify Tempo before retrying. Details withheld.",
              file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
