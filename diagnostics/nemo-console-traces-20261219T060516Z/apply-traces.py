#!/usr/bin/env python3
"""Apply the nemo-console-traces pipeline and an adapted provider patch.

The vendor toolkit refuses this provider because default-injection references a
model-free ConfigMap instead of the built-in one. This driver reuses the
toolkit's own manifest builders, guards and server dry runs, and only adapts the
provider patch so it appends to the existing ConfigMap lists instead of
expecting the demo layout. Read-only unless --apply is given with --server.
"""
import argparse
import json
import os
import sys
from pathlib import Path

SCRIPTS = "/Users/haozhao/Documents/MiniMax/MaaSwithGuardrail/pkg-trace/nemo-console-traces-1.0.0/nemo-console-traces/scripts"
sys.path.insert(0, SCRIPTS)

import pipeline as p  # noqa: E402
import trace as T  # noqa: E402
from pipeline import require  # noqa: E402


DEFAULT_TELEMETRY = {"pull": {"exporter": {"prometheus": {"host": "0.0.0.0", "port": 8888}}}}


def compare_resource(want, live):
    """Toolkit comparison, except for the operator-defaulted collector telemetry block."""
    if want["kind"] != "OpenTelemetryCollector":
        T.compare(want, live)
        return
    require(T.contains(want, live), "Conflict on OpenTelemetryCollector. Refusing adoption or replacement.")
    config, need = live["spec"]["config"], want["spec"]["config"]
    require(all(config.get(k) == need[k] for k in ("exporters", "receivers", "extensions", "processors")),
            "Collector configuration drift. Inspect exporters, receivers, extensions and processors.")
    require(config["service"].get("pipelines") == need["service"]["pipelines"], "Collector pipeline drift.")
    require(config["service"].get("extensions") == need["service"]["extensions"], "Collector extension drift.")
    require(not config.get("connectors"), "Unexpected collector connectors.")
    telemetry = config["service"].get("telemetry") or {}
    readers = (telemetry.get("metrics") or {}).get("readers") or []
    require(not set(telemetry) - {"metrics"} and all(r == DEFAULT_TELEMETRY for r in readers),
            "Unexpected collector telemetry configuration.")
    if readers:
        print("  accepted operator-defaulted service.telemetry (prometheus reader on 8888)")


def create(c, resources, a):
    pending = []
    for r in resources:
        ns, key, kind = T.space(r), T.name(r), r["kind"]
        title = f"{kind} {ns or '(cluster)'}/{key}"
        found = c.get(T.KINDS[kind], key, ns, optional=True)
        T.emit(a.output, r, kind + "-" + key + ".json")
        if found:
            compare_resource(r, found)
            print("Matched", title)
            continue
        print("Plan create", title)
        args = ["create"] + T.scope(ns) + ["-f", "-", "-o", "json"]
        try:
            compare_resource(r, json.loads(c.call(args + ["--dry-run=server"], r)))
        except ValueError as exc:
            raise ValueError(f"Preview for {title} failed. {exc}") from None
        pending.append((args, r, title))
    if a.apply:
        for args, r, title in pending:
            print("Creating", title, flush=True)
            compare_resource(r, json.loads(c.call(args, r)))


def common(c, a):
    cr = c.get(T.NEMO, p.PROVIDER, p.TNS)
    p.identity(cr)
    T.schema_check(c, cr)
    T.policy(c)
    d = T.workload(c, cr)
    ns = T.map_location(c, a.config_ns)
    require(T.dig(c.get("namespaces", a.project), "status", "phase") == "Active", "Collector project is not Active.")
    require(a.project not in (p.TNS, ns, T.space(d), "default", "kube-system", "openshift")
            and not a.project.startswith(("kube-", "openshift-")), "Use a dedicated collector project.")
    require(T.plugin(c), "Enable the distributed tracing UIPlugin first.")
    target = T.writer_gateway(c, a, T.selected(c, a))
    T.ca_check(c, d, a.ca_path, False, a.project)
    return cr, d, ns, target


def stage_pipeline(c, a):
    cr, d, ns, target = common(c, a)
    require(T.dig(cr, "status", "phase") == "Ready", "Restore NeMo Ready first.")
    manifests = p.manifests(a.project, target, a.tenant, T.space(d),
                            T.dig(d, "spec", "selector", "matchLabels"), a.reader, a.exporter)
    maps = p.overlays(ns)
    print("The collector writes to the selected Tempo tenant only.")
    create(c, manifests + maps, a)
    return 0


def provider_ops(cr, a):
    configs = p.identity(cr)
    meta, spec = cr["metadata"], cr["spec"]
    ops = [{"op": "test", "path": "/metadata/" + k, "value": meta[k]} for k in ("uid", "resourceVersion")]
    current = spec.get("env") or []
    require(isinstance(current, list), "Unsupported env layout.")
    require(not (meta.get("annotations") or {}).get(p.MARK), "Provider already carries the tracing marker.")
    require(not [x for x in current if str(x.get("name", "")).startswith("OTEL_")],
            "Existing OTEL_* environment detected. Refusing to override.")
    env = p.environment(a.project, a.ca_path)
    entries = [{"name": k, "value": v} for k, v in env.items()]
    had_env = spec.get("env") is not None
    sign = p.fingerprint(env, had_env, a.project)
    for i, config in enumerate(configs):
        overlay = p.overlay_name(config["name"])
        maps = config.get("configMaps") or []
        require(maps and overlay not in maps, "Unexpected ConfigMap list for " + config["name"])
        ops.append({"op": "add", "path": f"/spec/nemoConfigs/{i}/configMaps/-", "value": overlay})
        print("  append", overlay, "to", config["name"], maps)
    if meta.get("annotations") is None:
        ops.append({"op": "add", "path": "/metadata/annotations", "value": {}})
    ops.append({"op": "add", "path": "/metadata/annotations/" + p.MARK.replace("/", "~1"), "value": sign})
    if had_env:
        ops.extend({"op": "add", "path": "/spec/env/-", "value": e} for e in entries)
    else:
        ops.append({"op": "add", "path": "/spec/env", "value": entries})
    print("  add trace environment entries:", ", ".join(sorted(env)))
    return ops


def rollback_ops(cr, a):
    configs = p.identity(cr)
    meta, spec = cr["metadata"], cr["spec"]
    mark = (meta.get("annotations") or {}).get(p.MARK)
    require(mark, "No managed tracing marker. Nothing to roll back.")
    env = p.environment(a.project, a.ca_path)
    entries = [{"name": k, "value": v} for k, v in env.items()]
    current = spec.get("env") or []
    positions = [i for i, x in enumerate(current) if str(x.get("name", "")).startswith("OTEL_")]
    require(positions and all(current[i] in entries for i in positions) and all(e in current for e in entries),
            "Trace env drift. Review the live CR before rolling back.")
    ops = [{"op": "test", "path": "/metadata/" + k, "value": meta[k]} for k in ("uid", "resourceVersion")]
    for i, config in enumerate(configs):
        maps = config.get("configMaps") or []
        overlay = p.overlay_name(config["name"])
        require(maps and maps[-1] == overlay, "Overlay is not the last entry for " + config["name"])
        ops.append({"op": "remove", "path": f"/spec/nemoConfigs/{i}/configMaps/{len(maps) - 1}"})
    if not mark.startswith("v1-present-"):
        require(len(current) == len(entries), "Unexpected env layout for rollback.")
        ops.append({"op": "remove", "path": "/spec/env"})
    else:
        ops.extend({"op": "remove", "path": f"/spec/env/{i}"} for i in reversed(positions))
    ops.append({"op": "remove", "path": "/metadata/annotations/" + p.MARK.replace("/", "~1")})
    return ops


def stage_provider(c, a, reverse=False):
    cr, d, ns, target = common(c, a)
    ops = rollback_ops(cr, a) if reverse else provider_ops(cr, a)
    T.emit(a.output, ops, "oss-nemo-rollback.json" if reverse else "oss-nemo-patch.json")
    print("Provider JSON patch changes only the marker, the ConfigMap lists and the trace environment.")
    cmd = ["patch", T.NEMO, p.PROVIDER, "-n", p.TNS, "--type=json", "--patch-file=/dev/stdin", "-o", "json"]
    for dry in ([True, False] if a.apply else [True]):
        result = json.loads(c.call(cmd + (["--dry-run=server"] if dry else []), ops))
        require(T.dig(result, "metadata", "uid") == T.dig(cr, "metadata", "uid"), "Unexpected provider identity.")
        if reverse:
            require(not T.dig(result, "metadata", "annotations", p.MARK), "Rollback marker retained unexpectedly.")
            for config in result["spec"]["nemoConfigs"]:
                require(p.overlay_name(config["name"]) not in (config.get("configMaps") or []),
                        "Overlay retained unexpectedly.")
        else:
            env = p.environment(a.project, a.ca_path)
            for config in result["spec"]["nemoConfigs"]:
                require(p.overlay_name(config["name"]) in (config.get("configMaps") or []),
                        "Overlay was pruned by admission.")
            present = {x.get("name"): x.get("value") for x in (result["spec"].get("env") or [])}
            require(all(present.get(k) == v for k, v in env.items()), "Trace environment was pruned by admission.")
        print("Provider server preview passed." if dry else "Patch accepted. Verify operator reconciliation and pod readiness.")
    return 0


def apps_namespace(c):
    dscis = c.get(T.DSCI)
    require(len(dscis) == 1, "Expected one DSCInitialization.")
    return T.dig(dscis[0], "spec", "applicationsNamespace") or "redhat-ods-applications"


def stage_fork(c, a):
    """One ConfigMap per config: copy the built-in PII config, add the overlay, retarget the provider."""
    cr = c.get(T.NEMO, p.PROVIDER, p.TNS)
    p.identity(cr)
    T.schema_check(c, cr)
    T.policy(c)
    T.workload(c, cr)
    ns = T.map_location(c, a.config_ns)
    require(ns == p.TNS, "Forked configurations must live in the tenant namespace.")
    builtin = c.get("configmaps", p.BUILTIN + "default-pii", apps_namespace(c))
    want_data = dict(builtin.get("data") or {}, **{p.TRACE_FILE: p.OVERLAY})
    pii_name = "oss-default-pii"
    found = c.get("configmaps", pii_name, p.TNS, optional=True)
    if found:
        require(found.get("data") == want_data and not found.get("binaryData"),
                "oss-default-pii exists with different content. Review before continuing.")
        print("Matched ConfigMap", p.TNS + "/" + pii_name)
    else:
        manifest = {"apiVersion": "v1", "kind": "ConfigMap",
                    "metadata": {"name": pii_name, "namespace": p.TNS, "labels": {p.LABEL: p.OWNER}},
                    "data": want_data}
        T.emit(a.output, manifest, "ConfigMap-" + pii_name + ".json")
        args = ["create", "-n", p.TNS, "-f", "-", "-o", "json"]
        require(json.loads(c.call(args + ["--dry-run=server"], manifest)).get("data") == want_data,
                "PII copy preview differs.")
        print("Plan create ConfigMap", p.TNS + "/" + pii_name)
        if a.apply:
            require(json.loads(c.call(args, manifest)).get("data") == want_data, "PII copy was altered on create.")
            print("Created ConfigMap", p.TNS + "/" + pii_name)
    inj = c.get("configmaps", "oss-default-injection", p.TNS)
    inj_data = inj.get("data") or {}
    if p.TRACE_FILE in inj_data:
        require(inj_data[p.TRACE_FILE] == p.OVERLAY, "Unexpected existing overlay in oss-default-injection.")
        print("Matched overlay key in", p.TNS + "/oss-default-injection")
    else:
        ops = [{"op": "test", "path": "/metadata/resourceVersion", "value": inj["metadata"]["resourceVersion"]},
               {"op": "add", "path": "/data/" + p.TRACE_FILE, "value": p.OVERLAY}]
        T.emit(a.output, ops, "oss-default-injection-patch.json")
        cmd = ["patch", "configmaps", "oss-default-injection", "-n", p.TNS, "--type=json",
               "--patch-file=/dev/stdin", "-o", "json"]
        for dry in ([True, False] if a.apply else [True]):
            result = json.loads(c.call(cmd + (["--dry-run=server"] if dry else []), ops))
            require({k: v for k, v in result["data"].items() if k != p.TRACE_FILE} == inj_data,
                    "Existing injection configuration changed unexpectedly.")
            require(result["data"].get(p.TRACE_FILE) == p.OVERLAY, "Overlay missing after patch.")
            print("Injection ConfigMap", "server preview passed." if dry else "patch accepted.")
    ops = [{"op": "test", "path": "/metadata/" + k, "value": cr["metadata"][k]} for k in ("uid", "resourceVersion")]
    targets = {}
    for i, config in enumerate(configs_of(cr)):
        target = pii_name if config["name"] == "default-pii" else "oss-default-injection"
        targets[config["name"]] = target
        ops.append({"op": "replace", "path": f"/spec/nemoConfigs/{i}/configMaps", "value": [target]})
        print("  set", config["name"], "configMaps ->", [target])
    T.emit(a.output, ops, "oss-nemo-retarget.json")
    cmd = ["patch", T.NEMO, p.PROVIDER, "-n", p.TNS, "--type=json", "--patch-file=/dev/stdin", "-o", "json"]
    for dry in ([True, False] if a.apply else [True]):
        result = json.loads(c.call(cmd + (["--dry-run=server"] if dry else []), ops))
        require(T.dig(result, "metadata", "uid") == T.dig(cr, "metadata", "uid"), "Unexpected provider identity.")
        for config in result["spec"]["nemoConfigs"]:
            require(config.get("configMaps") == [targets[config["name"]]], "ConfigMap list was not applied as intended.")
        env = p.environment(a.project, a.ca_path)
        present = {x.get("name"): x.get("value") for x in (result["spec"].get("env") or [])}
        require(all(present.get(k) == v for k, v in env.items()), "Trace environment was pruned by admission.")
        require(T.dig(result, "metadata", "annotations", p.MARK), "Tracing marker was pruned by admission.")
        print("Provider", "server preview passed." if dry else "patch accepted. Watch the rollout.")
    return 0


def configs_of(cr):
    return p.identity(cr)


def stage_unfork(c, a):
    """Restore the vendor PII reference and remove the trace environment. Keeps oss-default-pii unreferenced."""
    cr = c.get(T.NEMO, p.PROVIDER, p.TNS)
    configs = p.identity(cr)
    require((cr["metadata"].get("annotations") or {}).get(p.MARK), "No managed tracing marker. Nothing to roll back.")
    env = p.environment(a.project, a.ca_path)
    entries = [{"name": k, "value": v} for k, v in env.items()]
    current = cr["spec"].get("env") or []
    positions = [i for i, x in enumerate(current) if str(x.get("name", "")).startswith("OTEL_")]
    require(positions and all(current[i] in entries for i in positions) and all(e in current for e in entries),
            "Trace env drift. Review the live CR before rolling back.")
    ops = [{"op": "test", "path": "/metadata/" + k, "value": cr["metadata"][k]} for k in ("uid", "resourceVersion")]
    for i, config in enumerate(configs):
        target = p.BUILTIN + config["name"] if config["name"] == "default-pii" else "oss-default-injection"
        ops.append({"op": "replace", "path": f"/spec/nemoConfigs/{i}/configMaps", "value": [target]})
        print("  restore", config["name"], "configMaps ->", [target])
    mark = cr["metadata"]["annotations"][p.MARK]
    if not mark.startswith("v1-present-"):
        require(len(current) == len(entries), "Unexpected env layout for rollback.")
        ops.append({"op": "remove", "path": "/spec/env"})
    else:
        ops.extend({"op": "remove", "path": f"/spec/env/{i}"} for i in reversed(positions))
    ops.append({"op": "remove", "path": "/metadata/annotations/" + p.MARK.replace("/", "~1")})
    T.emit(a.output, ops, "oss-nemo-unfork.json")
    cmd = ["patch", T.NEMO, p.PROVIDER, "-n", p.TNS, "--type=json", "--patch-file=/dev/stdin", "-o", "json"]
    for dry in ([True, False] if a.apply else [True]):
        result = json.loads(c.call(cmd + (["--dry-run=server"] if dry else []), ops))
        require(T.dig(result, "metadata", "uid") == T.dig(cr, "metadata", "uid"), "Unexpected provider identity.")
        require(not T.dig(result, "metadata", "annotations", p.MARK), "Rollback marker retained unexpectedly.")
        print("Provider", "server preview passed." if dry else "rollback accepted. Watch the rollout.")
    return 0


def main():
    q = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    q.add_argument("stage", choices=("pipeline", "provider", "rollback", "fork", "unfork"))
    q.add_argument("--project", default="nemo-observe")
    q.add_argument("--tempo-ns")
    q.add_argument("--tempo-name", default="nemo")
    q.add_argument("--tenant", default="nemo-guardrails")
    q.add_argument("--config-ns", default="models-as-a-service")
    q.add_argument("--exporter", choices=("otlp", "otlp_grpc"), default="otlp")
    q.add_argument("--reader")
    q.add_argument("--output")
    q.add_argument("--server")
    q.add_argument("--apply", action="store_true")
    a = q.parse_args()
    a.tempo_ns = a.tempo_ns or a.project
    a.ca_path = p.CA
    try:
        require(not a.apply or a.server, "--apply requires --server with the exact API URL.")
        require(not a.output or not Path(a.output).exists(), "Use an unused --output folder.")
        os.umask(0o077)
        c = T.Client(a.server)
        if a.stage == "pipeline":
            rc = stage_pipeline(c, a)
        elif a.stage in ("provider", "rollback"):
            rc = stage_provider(c, a, a.stage == "rollback")
        elif a.stage == "fork":
            rc = stage_fork(c, a)
        else:
            rc = stage_unfork(c, a)
        if not a.apply:
            print("Preview only. If authorized, repeat the stage with --apply --server", c.server)
        return rc
    except ValueError as exc:
        print("Stopped.", str(exc), file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print("Stopped. Check object schema and local permissions. Raw errors suppressed.", file=sys.stderr)
    if a.apply:
        print("Check live state for partial changes before retrying. No cleanup was attempted.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
