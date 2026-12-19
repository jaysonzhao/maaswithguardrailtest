"""Build the trace-only collection pipeline and guarded NeMo JSON patches."""
import hashlib
import json
import re

import backend

PROVIDER = "oss-nemo"
TNS = "models-as-a-service"
SERVICE = "oss-nemo-otlp"
COLLECTOR = "oss-nemo-traces"
ACCOUNT = "oss-nemo-tempo"
TLS_SECRET = "oss-nemo-otlp-tls"
ROOT = "/var/run/secrets/kubernetes.io/serviceaccount"
CA = ROOT + "/service-ca.crt"
TRACE_FILE = "zz-oss-nemo-tracing.yaml"
IDS = ("default-pii", "default-injection")
BUILTIN = "trustyai-service-operator-nemo-guardrails-"
MARK = "demo.openshift.ai/nemo-tracing"
LABEL = "app.kubernetes.io/managed-by"
OWNER = "oss-nemo-console-traces"
OTEL = "opentelemetry.io/v1beta1"
OVERLAY = """tracing:
  enabled: true
  span_format: opentelemetry
  enable_content_capture: false
  adapters:
    - name: OpenTelemetry
"""


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def obj(version, kind, name, ns, **data):
    return {"apiVersion": version, "kind": kind,
            "metadata": {"name": name, "namespace": ns}, **data}


def label(resources):
    for resource in resources:
        resource["metadata"].setdefault("labels", {})[LABEL] = OWNER
    return resources


def overlay_name(config):
    return "oss-nemo-trace-" + config.split("-")[-1]


def overlays(ns):
    return label([obj("v1", "ConfigMap", overlay_name(i), ns, immutable=True,
                      data={TRACE_FILE: OVERLAY}) for i in IDS])


def environment(ns, ca=CA):
    require(ca.startswith("/") and ".." not in ca and re.fullmatch(r"/[A-Za-z0-9._/-]+", ca),
            "Use a verified absolute certificate bundle path.")
    return {"OTEL_SERVICE_NAME": PROVIDER,
            "OTEL_EXPORTER_OTLP_ENDPOINT": f"https://{SERVICE}.{ns}.svc:4317",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc",
            "OTEL_EXPORTER_OTLP_CERTIFICATE": ca,
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_LOGS_EXPORTER": "none",
            "OTEL_METRICS_EXPORTER": "none",
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false"}


def transform(workload_ns):
    # Keep only low-cardinality, fixed labels derived from known instrumented names.
    # Never infer a positive or negative policy decision from HTTP or span status.
    span = ['delete_key(attributes, "nemo.check")',
            'delete_key(attributes, "nemo.phase")',
            'delete_key(attributes, "nemo.stopped")']
    for field in ("rail.name", "action.name", "config_id", "guardrails.config_id", "guardrails.config.id", "action.param.classifier"):
        for check, expr in (("pii", "(?i)(pii|presidio|sensitive[ _-]?(data|info)|mask[ _-]?personal)"),
                            ("prompt-injection", "(?i)(prompt[ _-]?injection|default-injection)")):
            span.append(f'set(attributes["nemo.check"], "{check}") where IsString(attributes["{field}"]) and IsMatch(attributes["{field}"], "{expr}")')
    # Classifier names can be generic. Unknown means that no specific identity was observed.
    span += ['set(attributes["nemo.check"], "pii") where IsMatch(name, "(?i)(pii|presidio|sensitive[ _-]?data)")',
             'set(attributes["nemo.check"], "prompt-injection") where IsMatch(name, "(?i)(prompt[ _-]?injection|default-injection)")',
             'set(attributes["nemo.phase"], "input") where attributes["rail.type"] == "input" or attributes["rail.type"] == "Input"',
             'set(attributes["nemo.phase"], "output") where attributes["rail.type"] == "output" or attributes["rail.type"] == "Output"',
             'set(attributes["nemo.stopped"], true) where attributes["rail.stop"] == true',
             'keep_keys(attributes, ["nemo.check", "nemo.phase", "nemo.stopped"])',
             'set(status.message, "")',
             'set(name, "nemo.operation") where name != "guardrails.request" and name != "guardrails.rail" and name != "guardrails.action"',
             'set(name, "nemo.pii") where attributes["nemo.check"] == "pii"',
             'set(name, "nemo.prompt-injection") where attributes["nemo.check"] == "prompt-injection"']
    return {"error_mode": "propagate", "trace_statements": [
        {"context": "resource", "statements": [
            'keep_keys(attributes, ["service.name", "k8s.namespace.name"])',
            'set(attributes["service.name"], "oss-nemo")',
            f'set(attributes["k8s.namespace.name"], "{workload_ns}")']},
        {"context": "scope", "statements": ['delete_matching_keys(attributes, ".*")']},
        {"context": "span", "statements": span},
        {"context": "spanevent", "statements": ['delete_matching_keys(attributes, ".*")',
                                                  'set(name, "nemo.event")']}]}


def manifests(ns, gateway, tenant, workload_ns, selector, reader=None, exporter="otlp_grpc"):
    require(selector and all(isinstance(b, str) for b in selector.values()), "Expected NeMo pod matchLabels.")
    require(exporter in ("otlp_grpc", "otlp"), "Unexpected exporter.")
    tls = {"cert_file": "/etc/nemo-otlp/tls.crt", "key_file": "/etc/nemo-otlp/tls.key"}
    key = exporter + "/tempo"
    cfg = {"receivers": {"otlp": {"protocols": {"grpc": {"endpoint": "0.0.0.0:4317", "tls": tls}}}},
           "extensions": {"bearertokenauth": {"filename": ROOT + "/token"}},
           "processors": {"memory_limiter": {"check_interval": "2s", "limit_percentage": 75,
                                             "spike_limit_percentage": 15},
                          "transform/privacy": transform(workload_ns),
                          "batch": {"timeout": "2s", "send_batch_size": 256}},
           "exporters": {key: {"endpoint": gateway, "tls": {"insecure": False, "ca_file": CA},
                               "auth": {"authenticator": "bearertokenauth"},
                               "headers": {"X-Scope-OrgID": tenant}}},
           "service": {"extensions": ["bearertokenauth"], "pipelines": {"traces": {
               "receivers": ["otlp"], "processors": ["memory_limiter", "transform/privacy", "batch"],
               "exporters": [key]}}}}
    # Use the OpenTelemetry operator's standard deployment pod label.
    pods = {"app.kubernetes.io/name": COLLECTOR + "-collector"}
    svc = obj("v1", "Service", SERVICE, ns, spec={"selector": pods,
              "ports": [{"name": "otlp-grpc", "port": 4317, "targetPort": 4317, "protocol": "TCP"}]})
    svc["metadata"]["annotations"] = {"service.beta.openshift.io/serving-cert-secret-name": TLS_SECRET}
    policy = obj("networking.k8s.io/v1", "NetworkPolicy", SERVICE, ns,
                 spec={"podSelector": {"matchLabels": pods}, "policyTypes": ["Ingress"],
                       "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": workload_ns}},
                                              "podSelector": {"matchLabels": selector}}],
                                    "ports": [{"port": 4317, "protocol": "TCP"}]}]})
    coll = obj(OTEL, "OpenTelemetryCollector", COLLECTOR, ns, spec={
        "mode": "deployment", "serviceAccount": ACCOUNT, "replicas": 1,
        "resources": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"memory": "512Mi"}},
        "volumes": [{"name": "receiver-tls", "secret": {"secretName": TLS_SECRET}}],
        "volumeMounts": [{"name": "receiver-tls", "mountPath": "/etc/nemo-otlp", "readOnly": True}],
        "config": cfg})
    return label([obj("v1", "ServiceAccount", ACCOUNT, ns)] + backend.rbac(ns, ACCOUNT, tenant, reader)
                 + [policy, svc, coll])


def identity(cr):
    spec = cr["spec"]
    require(cr["metadata"].get("name") == PROVIDER and cr["metadata"].get("namespace") == TNS
            and spec.get("aiGatewayMode") is True, "Expected the default-tenant gateway provider oss-nemo.")
    configs = spec.get("nemoConfigs") or []
    require(len(configs) == 2 and {x["name"] for x in configs} == set(IDS),
            "Expected exactly default-pii and default-injection. Preserve unfamiliar configurations.")
    return configs


def fingerprint(env, had_env, ns):
    data = json.dumps([env, had_env, ns, OVERLAY], sort_keys=True).encode()
    return "v1-" + ("present-" if had_env else "absent-") + hashlib.sha256(data).hexdigest()[:16]


def patch(cr, ns, ca=CA, rollback=False):
    """Append overlay references and trace environment only. Never serialize other env values."""
    configs = identity(cr)
    meta, spec = cr["metadata"], cr["spec"]
    ops = [{"op": "test", "path": "/metadata/" + k, "value": meta[k]} for k in ("uid", "resourceVersion")]
    current = spec.get("env") or []
    require(isinstance(current, list), "Unsupported env layout.")
    env = environment(ns, ca)
    entries = [{"name": k, "value": v} for k, v in env.items()]
    mark = (meta.get("annotations") or {}).get(MARK)
    marked = bool(mark)
    require(marked or not rollback, "No managed telemetry marker. Nothing to roll back.")
    had_env = mark.startswith("v1-present-") if marked else spec.get("env") is not None
    sign = fingerprint(env, had_env, ns)
    if marked:
        require(sign == mark, "Tracing marker differs. Check project, CA path and installation version.")
    for i, config in enumerate(configs):
        key = config["name"]
        overlay = overlay_name(key)
        expected = [BUILTIN + key] + ([overlay] if marked else [])
        require(config.get("configMaps") == expected, "ConfigMap list differs from the expected demo. Stop for review.")
        if rollback:
            ops.append({"op": "remove", "path": f"/spec/nemoConfigs/{i}/configMaps/1"})
        elif not marked:
            ops.append({"op": "add", "path": f"/spec/nemoConfigs/{i}/configMaps/-", "value": overlay})
    marker_path = "/metadata/annotations/" + MARK.replace("/", "~1")
    positions = [i for i, x in enumerate(current) if x["name"].startswith("OTEL_")]
    if marked:
        require(len(positions) == len(entries) and all(current[i] in entries for i in positions)
                and all(e in current for e in entries), "Trace env drift. Check the live CR before editing.")
        if not rollback:
            return []
        if not had_env and len(current) == len(entries):
            ops.append({"op": "remove", "path": "/spec/env"})
        else:
            ops.extend({"op": "remove", "path": f"/spec/env/{i}"} for i in reversed(positions))
        ops.append({"op": "remove", "path": marker_path})
    else:
        require(not positions, "Existing OTEL_* environment detected. Refusing to override.")
        if meta.get("annotations") is None:
            ops.append({"op": "add", "path": "/metadata/annotations", "value": {}})
        ops.append({"op": "add", "path": marker_path, "value": sign})
        if had_env:
            ops.extend({"op": "add", "path": "/spec/env/-", "value": e} for e in entries)
        else:
            ops.append({"op": "add", "path": "/spec/env", "value": entries})
    return ops
