#!/usr/bin/env python3
"""Manage a dedicated NeMo to OpenTelemetry to Tempo trace pipeline. Read-only by default."""
import argparse
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import backend
import pipeline as p
from pipeline import require

NEMO = "nemoguardrails.trustyai.opendatahub.io"
POL = "aiguardrails.aigateway.opendatahub.io"
TEN = "aitenants.maas.opendatahub.io"
MTC = "maastenantconfigs.maas.opendatahub.io"
SUB = "maassubscriptions.maas.opendatahub.io"
DSCI = "dscinitializations.dscinitialization.opendatahub.io"
MODEL = "gpt-oss-20b"
REF = "maasmodelrefs.maas.opendatahub.io"
PLUGIN = "uiplugins.observability.openshift.io"
COLL = "opentelemetrycollectors.opentelemetry.io"
MONO = "tempomonolithics.tempo.grafana.com"
STACK = "tempostacks.tempo.grafana.com"
CRD = "customresourcedefinitions.apiextensions.k8s.io"
KINDS = {"UIPlugin": PLUGIN, "OpenTelemetryCollector": COLL, "TempoStack": STACK, "TempoMonolithic": MONO,
         "Service": "services", "ServiceAccount": "serviceaccounts", "ConfigMap": "configmaps",
         "ClusterRole": "clusterroles.rbac.authorization.k8s.io", "ClusterRoleBinding": "clusterrolebindings.rbac.authorization.k8s.io",
         "NetworkPolicy": "networkpolicies.networking.k8s.io"}


def dig(x, *parts):
    for part in parts:
        if not isinstance(x, dict):
            return None
        x = x.get(part)
    return x


def valid(s):
    return isinstance(s, str) and re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", s)


def name(x):
    return x["metadata"]["name"]


def space(x):
    return x["metadata"].get("namespace")


def scope(ns):
    return ["-n", ns] if ns else []


def conditions(x):
    return {c["type"]: c["status"] for c in dig(x, "status", "conditions") or []}


def oc(cmd, data=None):
    try:
        r = subprocess.run(["oc"] + cmd, input=data, text=True, capture_output=True, check=False, timeout=50)
    except FileNotFoundError:
        raise ValueError("Install the oc CLI first.") from None
    except (OSError, subprocess.SubprocessError):
        raise ValueError("oc unavailable or timed out. Check state before retrying.") from None
    if r.returncode:
        reason = "oc failed. Check the installed schema, RBAC, admission and cluster events."
        for word, hint in [("forbidden", "Access denied."), ("unauthorized", "Log in again."),
                           ("certificate", "TLS error. Verify the CA."), ("notfound", "Object not found."),
                           ("conflict", "Resource changed."), ("denied the request", "Admission rejected the request."),
                           ("test failed", "Resource changed."), ("alreadyexists", "Creation conflict."),
                           ("resource type", "API unavailable. Check the operator."),
                           ("invalid", "Invalid manifest. Check the installed CRD and admission.")]:
            if word in r.stderr.lower():
                reason = hint
                break
        raise ValueError(reason)
    return r.stdout.strip()


class Client:
    def __init__(self, server):
        context = oc(["config", "current-context"])
        require(context and "\n" not in context, "Select an oc context.")
        flags = ["--context=" + context]
        self.server = oc(flags + ["whoami", "--show-server"])
        url = urlsplit(self.server)
        require(url.scheme == "https" and url.hostname and re.fullmatch(r"https://[A-Za-z0-9._:\[\]-]+/?", self.server),
                "Confirm a trusted HTTPS API endpoint.")
        require(server is None or self.server == server, "Wrong target cluster.")
        insecure = oc(flags + ["config", "view", "--minify", "-o",
                               "jsonpath={.clusters[0].cluster.insecure-skip-tls-verify}"])
        require(insecure in ("", "false"), "Use a kubeconfig with TLS verification enabled.")
        self.flags = flags + ["--server=" + self.server, "--insecure-skip-tls-verify=false", "--request-timeout=35s"]
        print("OpenShift API", self.server)

    def call(self, args, body=None):
        return oc(self.flags + args, json.dumps(body) if body is not None else None)

    def get(self, kind, key=None, ns=None, all_ns=False, optional=False, label=None):
        args = ["get", kind] + ([key, "--ignore-not-found"] if key else []) + (["-A"] if all_ns else scope(ns))
        if label:
            args.extend(["-l", label])
        try:
            result = self.call(args + ["-o", "json"])
        except ValueError as error:
            raise ValueError(f"Read {kind} {ns or ''}/{key or '*'} failed. {error}") from None
        if not key:
            return json.loads(result)["items"]
        item = json.loads(result) if result else None
        require(item or optional, f"Missing {kind} {ns or ''}/{key}.")
        require(not dig(item, "metadata", "deletionTimestamp"), f"Deleting {kind}/{key}.")
        return item


def contains(expected, live):
    if isinstance(expected, dict):
        return isinstance(live, dict) and all(k in live and contains(v, live[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(live, list) and len(expected) == len(live) and all(contains(a, b) for a, b in zip(expected, live))
    return expected == live


def compare(want, live):
    require(contains(want, live), f"Conflict on {want['kind']}/{name(want)}. Refusing adoption or replacement.")
    kind = want["kind"]
    if kind == "ConfigMap":
        require(want["data"] == live.get("data") and not live.get("binaryData"), "Unexpected overlay keys.")
    if kind in ("ClusterRole", "ClusterRoleBinding"):
        for k in ("rules", "subjects", "roleRef"):
            if k in want:
                require(want[k] == live[k], "Unexpected extra permission.")
        require(not live.get("aggregationRule"), "Aggregated role refused.")
    if kind == "Service":
        require(live["spec"]["selector"] == want["spec"]["selector"] and live["spec"].get("type", "ClusterIP") == "ClusterIP",
                "Unexpected collector Service routing.")
    if kind == "OpenTelemetryCollector":
        config = live["spec"]["config"]
        need_cfg = want["spec"]["config"]
        require(all(config.get(k) == need_cfg[k] for k in ("exporters", "receivers", "extensions", "processors"))
                and config["service"].get("pipelines") == need_cfg["service"]["pipelines"]
                and config["service"].get("extensions") == need_cfg["service"]["extensions"]
                and not config.get("connectors") and not config["service"].get("telemetry"),
                "Collector configuration drift. Inspect exporters, pipelines and telemetry.")


def emit(folder, item, filename):
    if folder:
        directory = Path(folder)
        directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        with (directory / filename).open("x") as f:
            json.dump(item, f, indent=2)
            f.write("\n")


def create(c, resources, a, verify_only=False):
    pending = []
    for r in resources:
        ns, key, kind = space(r), name(r), r["kind"]
        title = f"{kind} {ns or '(cluster)'}/{key}"
        found = c.get(KINDS[kind], key, ns, optional=True)
        if not verify_only:
            emit(a.output, r, kind + "-" + key + ".json")
        if found:
            compare(r, found)
            print("Matched", title)
            continue
        require(not verify_only, "Missing " + title + ". Complete the preceding stage.")
        print("Plan create", title)
        args = ["create"] + scope(ns) + ["-f", "-", "-o", "json"]
        try:
            result = json.loads(c.call(args + ["--dry-run=server"], r))
            compare(r, result)
        except ValueError as exc:
            raise ValueError(f"Preview for {title} failed. {exc}") from None
        pending.append((args, r, title))
    if a.apply and not verify_only:
        for args, r, title in pending:
            print("Creating", title, flush=True)
            compare(r, json.loads(c.call(args, r)))


def tenant_names(instance):
    settings = "tenants" if instance["kind"] == "TempoStack" else "multitenancy"
    return [x.get("tenantName") for x in dig(instance, "spec", settings, "authentication") or []]


def inventory(c):
    items = []
    for typ in (MONO, STACK):
        if c.get(CRD, typ, optional=True):
            items.extend(c.get(typ, all_ns=True))
    return items


def selected(c, a):
    data = inventory(c)
    matches = [x for x in data if space(x) == a.tempo_ns and name(x) == a.tempo_name]
    require(len(matches) <= 1, "Ambiguous Tempo instance name.")
    collisions = [x for x in data if a.tenant in tenant_names(x) and x not in matches]
    require(not collisions, "Tempo tenant name is already used by another instance. Choose a unique tenant.")
    return matches[0] if matches else None


def plugin(c):
    entries = c.get(PLUGIN)
    hits = [x for x in entries if dig(x, "spec", "type") == "DistributedTracing"]
    require(len(hits) <= 1, "Multiple distributed tracing UIPlugins. Resolve ownership.")
    return hits[0] if hits else None


def writer_gateway(c, a, instance):
    require(instance, "Select an existing multi-tenant Tempo instance or create one in the backend stage.")
    host = backend.gateway(instance, c.get("services", ns=a.tempo_ns), a.tenant)
    require(endpoint_count(c, a.tempo_ns, host.split(".")[0]), "Tempo gateway Service has no ready endpoints yet.")
    print("Tempo gateway", host, "  Tempo tenant", a.tenant)
    return host


def endpoint_count(c, ns, service):
    items = c.get("endpointslices.discovery.k8s.io", ns=ns, label="kubernetes.io/service-name=" + service)
    return sum(1 for item in items for ep in item.get("endpoints", []) if dig(ep, "conditions", "ready") is True)


def backend_stage(c, a):
    c.get("namespaces", a.tempo_ns)
    items = []
    instance = selected(c, a)
    if instance:
        require(not a.lab and not a.s3_secret, "Tempo already exists. Omit creation flags to reuse the verified instance.")
        writer_gateway(c, a, instance)
    else:
        require(a.lab or a.s3_secret, "No matching Tempo. Use --lab or --s3-secret NAME for new storage.")
        kind = MONO if a.lab else STACK
        c.get(CRD, kind)
        tenant_id = str(uuid.uuid5(uuid.NAMESPACE_URL, c.server + "/" + a.tempo_ns + "/" + a.tempo_name + "/" + a.tenant))
        args = (a.tempo_ns, a.tempo_name, a.tenant, tenant_id)
        if a.lab:
            print("Lab storage uses TempoMonolithic Technology Preview and a 10Gi PVC with the default storage class.")
            defaults = [s for s in c.get("storageclasses.storage.k8s.io") if
                        any(v == "true" and k.endswith("/is-default-class") for k, v in
                            (dig(s, "metadata", "annotations") or {}).items())]
            require(len(defaults) == 1, "Confirm one default storage class before using --lab.")
            items.append(backend.monolithic(*args))
        else:
            items.append(backend.stack(*args, a.s3_secret))
            require(c.call(["get", "secret", a.s3_secret, "-n", a.tempo_ns, "-o", "name"]), "Missing storage Secret.")
    active = plugin(c)
    if active:
        print("Reuse distributed tracing UIPlugin", name(active))
    else:
        items.append(backend.plugin())
    create(c, p.label(items), a)


def workload(c, cr):
    ns = dig(cr, "status", "workloadNamespace")
    require(valid(ns), "NeMo workload namespace unavailable. Check the CR status.")
    matches = []
    for key in (p.TNS + "-" + p.PROVIDER, p.PROVIDER):
        d = c.get("deployments.apps", key, ns, optional=True)
        if d:
            matches.append(d)
    require(len(matches) == 1, "Identify the unique operator-created NeMo deployment before continuing.")
    d = matches[0]
    selector = dig(d, "spec", "selector", "matchLabels")
    require(selector and not dig(d, "spec", "selector", "matchExpressions"), "Unsupported NeMo selector.")
    print("NeMo deployment", ns + "/" + name(d), "  available", dig(d, "status", "availableReplicas") or 0)
    return d


def ready_pods(c, d):
    selector = ",".join(k + "=" + v for k, v in dig(d, "spec", "selector", "matchLabels").items())
    return [x for x in c.get("pods", ns=space(d), label=selector)
            if not dig(x, "metadata", "deletionTimestamp") and conditions(x).get("Ready") == "True"]


def ca_check(c, d, ca, verify=False, collector_ns=None, handshake=False):
    pods = ready_pods(c, d)
    require(pods, "NeMo has no ready pods.")
    for pod in pods:
        containers = pod["spec"]["containers"]
        picked = [x for x in containers if "nemo" in x["name"].lower() or "nemo" in x["image"].lower()]
        if not picked and len(containers) == 1:
            picked = containers
        require(len(picked) == 1, "Cannot uniquely identify the NeMo serving container.")
        ctr = picked[0]
        mounts = {x["name"]: x["mountPath"] for x in ctr.get("volumeMounts", [])}
        env = ctr.get("env") or []
        desired = p.environment(collector_ns or "nemo-observe", ca)
        for e in env:
            key = e["name"]
            if key.startswith("OTEL_") and key not in ("OTEL_RESOURCE_ATTRIBUTES", "OTEL_PROPAGATORS"):
                require((key in desired and (collector_ns is None or e.get("value") == desired[key]))
                        or (key == "OTEL_SDK_DISABLED" and e.get("value") == "false"),
                        "A conflicting runtime OTEL setting was detected. Review the image and pod configuration.")
        if ca == p.CA:
            found = False
            for v in pod["spec"].get("volumes", []):
                if mounts.get(v["name"]) != p.ROOT:
                    continue
                for src in dig(v, "projected", "sources") or []:
                    cm = src.get("configMap") or {}
                    if cm.get("name") == "openshift-service-ca.crt" and (
                        not cm.get("items") or any(x.get("key") == x.get("path") == "service-ca.crt" for x in cm["items"])):
                        found = True
            require(found, "No standard service CA projection in the NeMo pod. Verify an existing bundle and use --ca-path.")
        else:
            # Only a user-selected nonstandard path requires pod exec. No file bytes are returned.
            code = "import ssl,sys;ssl.create_default_context(cafile=sys.argv[1])"
            require(c.call(["exec", "-n", space(d), name(pod), "-c", ctr["name"], "--", "python3", "-c", code, ca]) == "",
                    "Unable to validate the custom CA file in the serving container.")
        if handshake:
            probe = """import socket,ssl,sys
host=sys.argv[1]
ctx=ssl.create_default_context(cafile=sys.argv[2])
ctx.set_alpn_protocols(["h2"])
with socket.create_connection((host,4317),timeout=5) as conn:
    with ctx.wrap_socket(conn,server_hostname=host) as tls:
        if tls.selected_alpn_protocol()!="h2": sys.exit(4)
        print("verified")
"""
            target = p.SERVICE + "." + collector_ns + ".svc"
            require(c.call(["exec", "-n", space(d), name(pod), "-c", ctr["name"], "--", "python3", "-c",
                            probe, target, ca]) == "verified", "Collector TLS validation did not succeed.")
            print("TLS and HTTP/2 negotiated from", name(pod), "to", target)
        if verify:
            actual = {x["name"]: x.get("value") for x in ctr.get("env", [])}
            require(all(actual.get(k) == v for k, v in p.environment(collector_ns, ca).items()),
                    "A running NeMo pod lacks the expected trace environment. Inspect the rollout.")
            sources = set()
            for v in pod["spec"].get("volumes", []):
                if v["name"] not in mounts:
                    continue
                for src in [v] + (dig(v, "projected", "sources") or []):
                    key = dig(src, "configMap", "name")
                    if key:
                        sources.add(key)
            if not all(any(p.overlay_name(config) in src for src in sources) for config in p.IDS):
                print("REVIEW  Pod does not expose both original overlay names. Verify the operator's merged files before claiming success.")


def policy(c):
    rule = c.get(POL, "oss-checks", p.TNS)
    require(dig(rule, "spec", "provider", "nemo", "ref", "name") == p.PROVIDER, "Unrecognized NeMo provider.")
    checks = {x["name"]: x for x in rule["spec"]["checks"]}
    for check, cfg in zip(("pii", "prompt-injection"), p.IDS):
        require(dig(checks, check, "configId") == cfg and "Input" in (dig(checks, check, "phases") or []),
                "Guardrail check mapping differs. Review oss-checks.")
    tenant = c.get(TEN, p.TNS, "ai-tenants")
    def enabled(items, check):
        return any(dig(x, "ref", "name") == "oss-checks" and (not x.get("checks") or check in x["checks"]) for x in items or [])
    conf = c.get(MTC, "default-tenant", p.TNS, optional=True)
    shared = (dig(tenant, "spec", "guardrails") or []) + (dig(conf, "spec", "guardrails") or [])
    require(enabled(shared, "pii") and not enabled(shared, "prompt-injection"), "Unexpected tenant-level guardrails.")
    for suffix in ("free", "premium"):
        plan = c.get(SUB, MODEL + "-" + suffix, p.TNS)
        refs = [r for r in plan["spec"]["modelRefs"] if r.get("namespace") == "llm" and r.get("name") == MODEL]
        require(len(refs) == 1, "Subscription does not reference llm/gpt-oss-20b.")
        inj = enabled(refs[0].get("guardrails"), "prompt-injection") or enabled(plan["spec"].get("guardrails"), "prompt-injection")
        require(inj == (suffix == "premium"), "Prompt-injection attachment differs from the two-plan demo.")
        print("Subscription", name(plan), dig(plan, "status", "phase"), "  pii" + (" + prompt-injection" if inj else ""))
    model = c.get(REF, MODEL, "llm")
    print("Model llm/gpt-oss-20b", dig(model, "status", "phase"), "  resolved", dig(model, "status", "resolvedTenantRef"))
    if dig(model, "status", "phase") != "Ready" or dig(model, "status", "resolvedTenantRef") != p.TNS:
        print("REVIEW  Verify model readiness and tenant resolution before sending probes.")


def map_location(c, requested):
    dscis = c.get(DSCI)
    require(len(dscis) == 1, "Expected one DSCInitialization.")
    apps = dig(dscis[0], "spec", "applicationsNamespace") or "redhat-ods-applications"
    require(requested in (None, apps, p.TNS), "Overlay namespace must be the demo tenant or the applications namespace.")
    for cfg in p.IDS:
        cm = c.get("configmaps", p.BUILTIN + cfg, apps)
        data = cm.get("data") or {}
        require(data and p.TRACE_FILE not in data, "Empty configuration or overlay filename clash.")
        for filename, content in data.items():
            if filename.endswith((".yaml", ".yml")):
                require(not re.search(r"(?m)^(?:tracing|'tracing'|\"tracing\")\s*:", content),
                        "Existing tracing block detected. Do not merge competing tracing settings.")
    ns = requested or apps
    print("Built-in configurations", apps, "  new trace overlays", ns)
    return ns


def modify(c, cr, a, reverse=False):
    ops = p.patch(cr, a.project, a.ca_path, reverse)
    if not ops:
        print("Provider is already instrumented. Run verify.")
        return
    emit(a.output, ops, "oss-nemo-patch.json")
    print("Provider JSON patch changes only the marker, two ConfigMap lists and trace environment.")
    cmd = ["patch", NEMO, p.PROVIDER, "-n", p.TNS, "--type=json", "--patch-file=/dev/stdin", "-o", "json"]
    for dry in ([True, False] if a.apply else [True]):
        result = json.loads(c.call(cmd + (["--dry-run=server"] if dry else []), ops))
        require(dig(result, "metadata", "uid") == dig(cr, "metadata", "uid"), "Unexpected provider identity.")
        if reverse:
            require(not dig(result, "metadata", "annotations", p.MARK), "Rollback marker retained unexpectedly.")
            p.patch(result, a.project, a.ca_path)
        else:
            require(not p.patch(result, a.project, a.ca_path), "Trace configuration was pruned by admission.")
        print("Provider server preview passed." if dry else "Patch accepted. Verify operator reconciliation and pod readiness.")


def schema_check(c, cr):
    crd = c.get(CRD, NEMO)
    ver = cr["apiVersion"].split("/")[-1]
    spec = next((dig(x, "schema", "openAPIV3Schema", "properties", "spec", "properties")
                 for x in crd["spec"]["versions"] if x.get("served") and x.get("name") == ver), None)
    require(spec and dig(spec, "env", "type") == "array", "Installed NeMo CRD does not confirm spec.env. Review the installed version.")
    maps = dig(spec, "nemoConfigs", "items", "properties", "configMaps")
    require(maps and maps.get("type") == "array" and maps.get("maxItems", 2) >= 2,
            "Installed NeMo CRD does not confirm support for multiple ConfigMaps per configuration.")
    print("Schema exposes env and multiple ConfigMaps. Check gateway admission and runtime separately.")


def check(c, a):
    count = 0
    def attempt(title, fn):
        nonlocal count
        try:
            return fn()
        except (KeyError, TypeError):
            count += 1
            print("REVIEW", title, "unexpected API structure")
        except ValueError as exc:
            count += 1
            print("REVIEW", title, str(exc) if type(exc) is ValueError else "unexpected response")
    def plugins():
        active = plugin(c)
        print("Tracing UIPlugin", name(active) if active else "not installed")
        require(active, "Use the backend stage.")
    attempt("Console", plugins)
    def instances():
        rows = inventory(c)
        for x in rows:
            print(x["kind"], space(x) + "/" + name(x), "tenants", ", ".join(tenant_names(x)) or "none")
        if not rows:
            print("No Tempo instances discovered.")
        writer_gateway(c, a, selected(c, a))
    attempt("Tempo", instances)
    def project():
        require(dig(c.get("namespaces", a.project), "status", "phase") == "Active", "Tracing project not active.")
        coll = c.get(COLL, p.COLLECTOR, a.project, optional=True)
        print("Collector", p.COLLECTOR, "present" if coll else "absent")
        require(coll and endpoint_count(c, a.project, p.SERVICE), "No ready trace receiver. Check the pipeline stage.")
    attempt("Collector", project)
    attempt("Guardrails", lambda: policy(c))
    def provider():
        cr = c.get(NEMO, p.PROVIDER, p.TNS)
        print("NeMo phase", dig(cr, "status", "phase"))
        schema_check(c, cr)
        ops = p.patch(cr, a.project, a.ca_path)
        print("Trace environment", "not yet installed" if ops else "configured")
        d = workload(c, cr)
        ca_check(c, d, a.ca_path, False, a.project)
    attempt("NeMo", provider)
    attempt("ConfigMaps", lambda: map_location(c, a.config_ns))
    print("Read-only. Review items", count, "  No prompts or keys were sent.")
    return 2 if count else 0


def operate(c, a):
    if a.stage == "check":
        return check(c, a)
    if a.stage == "backend":
        backend_stage(c, a)
        return 0
    cr = c.get(NEMO, p.PROVIDER, p.TNS)
    if a.stage == "rollback":
        modify(c, cr, a, True)
        return 0
    if a.stage == "tls":
        require(endpoint_count(c, a.project, p.SERVICE), "No ready trace receiver.")
        ca_check(c, workload(c, cr), a.ca_path, False, a.project, True)
        return 0
    p.identity(cr)
    schema_check(c, cr)
    policy(c)
    d = workload(c, cr)
    ns = map_location(c, a.config_ns)
    require(dig(cr, "status", "phase") == "Ready", "Restore NeMo Ready, or use the targeted rollback if this rollout failed.")
    require(dig(c.get("namespaces", a.project), "status", "phase") == "Active", "Collector project is not Active.")
    require(a.project not in (p.TNS, ns, space(d), "default", "kube-system", "openshift")
            and not a.project.startswith(("kube-", "openshift-")), "Use a dedicated collector project.")
    require(plugin(c), "Enable the distributed tracing UIPlugin first.")
    target = writer_gateway(c, a, selected(c, a))
    ca_check(c, d, a.ca_path, a.stage == "verify", a.project)
    manifests = p.manifests(a.project, target, a.tenant, space(d), dig(d, "spec", "selector", "matchLabels"),
                            a.reader, a.exporter)
    maps = p.overlays(ns)
    if a.stage == "pipeline":
        p.patch(cr, a.project, a.ca_path)
        print("The collector writes to the selected Tempo tenant only.")
        if a.reader:
            print("Optional user with tenant-wide trace read permission", a.reader)
        create(c, manifests + maps, a)
        return 0
    create(c, manifests + maps, a, verify_only=True)
    require(endpoint_count(c, a.project, p.SERVICE), "No ready receiver. Check collector pods, Service selector and serving certificate.")
    if a.stage == "enable":
        modify(c, cr, a)
        return 0
    require(not p.patch(cr, a.project, a.ca_path), "Provider instrumentation has not been applied.")
    st = d.get("status") or {}
    replicas = dig(d, "spec", "replicas") or 1
    require(st.get("updatedReplicas") == st.get("availableReplicas") == st.get("replicas") == replicas and
            st.get("observedGeneration") == dig(d, "metadata", "generation"), "Wait until the entire rollout is available.")
    print("Infrastructure checks complete. Trace ingestion and visibility still need a real request.")
    print("Observe → Traces", a.tempo_ns + "/" + a.tempo_name, a.tenant)
    print('{ resource.service.name = "oss-nemo" }')
    print('{ resource.service.name = "oss-nemo" && span.nemo.check = "pii" }')
    print('{ resource.service.name = "oss-nemo" && span.nemo.check = "prompt-injection" }')
    return 0


def main(argv=None):
    q = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    q.add_argument("stage", nargs="?", choices=("check", "backend", "pipeline", "tls", "enable", "verify", "rollback"), default="check")
    q.add_argument("--project", default="nemo-observe", help="Dedicated collector project, default nemo-observe")
    q.add_argument("--tempo-ns", help="Tempo namespace, defaults to --project")
    q.add_argument("--tempo-name", default="nemo", help="Tempo instance name")
    q.add_argument("--tenant", default="nemo-guardrails", help="Unique Tempo tenant name")
    group = q.add_mutually_exclusive_group()
    group.add_argument("--lab", action="store_true", help="Create new demo TempoMonolithic with 10Gi default PVC")
    group.add_argument("--s3-secret", help="Create new TempoStack using this existing S3 Secret name")
    q.add_argument("--reader", help="Optional individual user for tenant-wide read access in pipeline")
    q.add_argument("--config-ns", help="Overlay namespace, defaults to DSCI applications namespace")
    q.add_argument("--exporter", choices=("otlp", "otlp_grpc"), default="otlp", help="Installed collector gRPC component name")
    q.add_argument("--ca-path", default=p.CA, help="Verified in-container service CA path if nonstandard")
    q.add_argument("--server", help="Expected HTTPS API address. Required with --apply")
    q.add_argument("--apply", action="store_true", help="Write only the selected stage after server dry runs")
    q.add_argument("--output", help="Write intended JSON manifests or guarded patch to an unused local folder")
    a = q.parse_args(argv)
    a.tempo_ns = a.tempo_ns or a.project
    try:
        require(all(valid(v) for v in (a.project, a.tempo_ns, a.tempo_name, a.tenant)), "Check project and tenant names.")
        require(a.stage == "backend" or not (a.lab or a.s3_secret), "Use creation flags only in backend.")
        require(a.stage not in ("check", "verify", "tls") or not (a.apply or a.output), "check, tls and verify do not patch resources.")
        require(a.stage != "check" or a.ca_path == p.CA, "Run check with the default path. A custom CA probe requires explicit pipeline, enable or verify.")
        p.environment(a.project, a.ca_path)
        require(not a.apply or a.server, "--apply requires the reviewed --server URL.")
        require(not a.reader or a.stage in ("pipeline", "enable", "verify"), "--reader is only used for pipeline, enable or verify.")
        require(not a.output or not Path(a.output).exists(), "Use an unused --output folder.")
        os.umask(0o077)
        c = Client(a.server)
        rc = operate(c, a)
        if a.stage not in ("check", "verify", "tls") and not a.apply:
            print("Preview only. If authorized, repeat the stage with --apply --server", c.server)
        return rc
    except ValueError as exc:
        print("Stopped.", str(exc) if type(exc) is ValueError else "Unexpected API response.", file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print("Stopped. Check object schema and local permissions. Raw errors suppressed.", file=sys.stderr)
    if a.apply:
        print("Check live state for partial changes before retrying. No cleanup was attempted.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
