#!/usr/bin/env python3
"""Opt-in NeMo input content for an isolated synthetic lab. Never edits a source ConfigMap."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from cluster import Cluster, Stop, need

NS, OBS = "models-as-a-service", "nemo-observe"
NEMO = ("nemoguardrails.trustyai.opendatahub.io", NS, "oss-nemo")
COL = ("opentelemetrycollectors.opentelemetry.io", OBS, "oss-nemo-traces")
IDS = ("default-pii", "default-injection")
CATALOG = "trustyai-service-operator-nemo-guardrails-"
ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
OWNER = "maas-guardrail-content"
KEY = "app.kubernetes.io/managed-by"
BASE = 'keep_keys(attributes, ["nemo.check", "nemo.phase", "nemo.stopped"])'
INPUT = 'keep_keys(attributes, ["nemo.check", "nemo.phase", "nemo.stopped", "guardrails.request.input", "guardrails.rail.input"])'
GUARD = 'delete_key(attributes, "guardrails.rail.input") where attributes["nemo.phase"] != "input"'
HIDE = ['delete_matching_keys(attributes, ".*")', 'set(name, "nemo.event")']
SHOW = [
    'delete_matching_keys(attributes, ".*") where name != "guardrails.user_message"',
    'keep_keys(attributes, ["user_message", "message", "content", "guardrails.user_message", "text", "body", "user_message.content"]) where name == "guardrails.user_message"',
    'set(name, "nemo.event") where name != "guardrails.user_message"',
]
SAFE_NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]")


def sha(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def yaml_value(data):
    try:
        import yaml
    except ImportError:
        raise Stop("Install PyYAML 6 in your private environment to inspect the NeMo source.") from None

    class Unique(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            value = super().construct_mapping(node, deep)
            need(len(value) == len(node.value), "Unsupported duplicate or merged YAML keys.")
            return value
    try:
        need(not any(isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
                     for t in yaml.scan(data)), "Unexpected YAML alias. Review manually.")
        return yaml.load(data, Loader=Unique)
    except yaml.YAMLError:
        raise Stop("Unsupported YAML in source ConfigMap. No contents printed.") from None


def amended(data):
    """Preserve source bytes outside the capture flag or new tracing stanza."""
    doc = yaml_value(data)
    need(isinstance(doc, dict), "Expected a mapping in the NeMo YAML file.")
    desired = copy.deepcopy(doc)
    if "tracing" in doc:
        tr = doc["tracing"]
        need(isinstance(tr, dict) and tr.get("enabled") is True and
             tr.get("adapters") == [{"name": "OpenTelemetry"}],
             "Expected only the default OpenTelemetry adapter. Review tracing destinations first.")
        need(tr.get("enable_content_capture", False) is False, "Source content flag is not disabled.")
        desired["tracing"]["enable_content_capture"] = True
        if "enable_content_capture" in tr:
            result, count = re.subn(r'(?mi)^([ \t]+enable_content_capture:[ \t]*)(false)(?=[ \t]*(?:#.*)?\r?$)',
                                    r'\g<1>true', data)
        else:
            def insert(m):
                return m.group(1) + "\n" + m.group(2) + "enable_content_capture: true\n" + m.group(2)
            result, count = re.subn(r'(?m)^(tracing:[ \t]*(?:#.*)?)\n( +)(?=[^ \r\n])', insert, data)
        need(count == 1, "Unsupported or ambiguous tracing stanza. Review the source YAML.")
    else:
        extra = ("tracing:\n  enabled: true\n  enable_content_capture: true\n"
                 "  span_format: opentelemetry\n  adapters:\n    - name: OpenTelemetry\n")
        desired.update(yaml_value(extra))
        result = data.rstrip() + "\n\n" + extra
    need(yaml_value(result) == desired, "YAML edit changed another setting. Stop.")
    return result


def source(c, config, catalog_ns):
    items = config.get("configMaps")
    ident = config["name"]
    need(isinstance(items, list) and items and all(isinstance(x, str) and SAFE_NAME.fullmatch(x)
         and not x.startswith("oss-capture-") for x in items), "Unexpected or already switched configMaps.")
    candidates = []
    for i, key in enumerate(items):
        where = catalog_ns if key == CATALOG + ident else NS
        cm = c.get("configmaps", where, key)
        need(not cm.get("binaryData") and cm.get("data"), "Expected a text-only source ConfigMap.")
        for fname, text in cm["data"].items():
            if not fname.endswith((".yaml", ".yml")):
                continue
            parsed = yaml_value(text)
            if isinstance(parsed, dict):
                candidates.append(("tracing" in parsed, fname in ("config.yaml", "config.yml"), i, fname, cm))
    for tier in (0, 1, None):
        matches = [x for x in candidates if tier is None or x[tier]]
        if matches:
            break
    need(len(matches) == 1, "No unique NeMo tracing or config YAML. Inspect each config reference.")
    _, _, i, filename, cm = matches[0]
    data = dict(cm["data"])
    data[filename] = amended(data[filename])
    name = "oss-capture-" + ident + "-" + sha(data)[:12]
    clone = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": NS,
              "labels": {KEY: OWNER}}, "immutable": True, "data": data}
    return {"id": ident, "index": i, "previous": items[i], "clone": name}, clone


def identities(spec):
    cfg = spec.get("nemoConfigs") or []
    need(spec.get("aiGatewayMode") is True and len(cfg) == 2 and {item["name"] for item in cfg} == set(IDS),
         "Expected oss-nemo in gateway mode with exactly default-pii and default-injection.")
    env = spec.get("env") or []
    need(isinstance(env, list), "Unsupported environment layout.")
    where = [i for i, x in enumerate(env) if x.get("name") == ENV]
    need(len(where) <= 1 and (not where or set(env[where[0]]) == {"name", "value"}),
         "Ambiguous or indirect content flag. Inspect locally.")
    return cfg, env, (where[0] if where else None)


def collector(spec):
    cfg = spec["config"]
    need(isinstance(cfg, dict), "Expected the OpenTelemetryCollector v1beta1 config object.")
    pipes = cfg["service"]["pipelines"]
    need(set(pipes) == {"traces"} and pipes["traces"]["processors"] == ["memory_limiter", "transform/privacy", "batch"]
         and pipes["traces"]["receivers"] == ["otlp"], "Unexpected collector pipeline. Do not widen it.")
    keys = pipes["traces"]["exporters"]
    need(len(keys) == 1 and keys[0] in ("otlp/tempo", "otlp_grpc/tempo"), "Unexpected trace exporter.")
    exporter = cfg["exporters"][keys[0]]
    headers = {k.lower(): v for k, v in exporter.get("headers", {}).items()}
    need(len(headers) == len(exporter.get("headers", {})) and
         headers.get("x-scope-orgid") == "nemo-guardrails" and exporter.get("endpoint") in
         ("tempo-nemo-gateway.nemo-observe.svc:4317", "tempo-nemo-gateway.nemo-observe.svc:8090")
         and exporter.get("auth", {}).get("authenticator") == "bearertokenauth"
         and not any(exporter.get("tls", {}).get(k) for k in ("insecure", "insecure_skip_verify"))
         and exporter.get("tls", {}).get("ca_file"), "Review Tempo destination, tenant, TLS or authentication.")
    transform = cfg["processors"]["transform/privacy"]
    need(transform.get("error_mode") == "propagate", "Unexpected collector error mode.")
    groups = transform["trace_statements"]
    need(len(groups) == 4 and {g["context"] for g in groups} == {"span", "spanevent", "scope", "resource"},
         "Unknown collector transform. Retain the current privacy controls.")
    index = {g["context"]: i for i, g in enumerate(groups)}
    span, event = (groups[index[k]]["statements"] for k in ("span", "spanevent"))
    hits = [(i, v) for i, v in enumerate(span) if v.startswith("keep_keys(")]
    need(len(hits) == 1 and hits[0][1] in (BASE, INPUT), "Unexpected span allowlist. Inspect the live transform.")
    is_capture = hits[0][1] == INPUT
    expected = [hits[0][0] + 1] if is_capture else []
    need([i for i, line in enumerate(span) if line == GUARD] == expected,
         "Input-phase guard missing or unexpected. Inspect the live transform.")
    need(event == (SHOW if is_capture else HIDE), "Unexpected event scrub rules. No changes made.")
    return index["span"], hits[0][0], index["spanevent"], is_capture


def test_ops(doc):
    return [{"op": "test", "path": "/metadata/" + k, "value": doc["metadata"][k]}
            for k in ("uid", "resourceVersion")]


def change_collector(doc, on):
    new = copy.deepcopy(doc["spec"])
    i, j, k, current = collector(new)
    need(on != current, "Collector is already in the requested state.")
    path = "/spec/config/processors/transform~1privacy/trace_statements/"
    ops = test_ops(doc)
    groups = new["config"]["processors"]["transform/privacy"]["trace_statements"]
    lines = groups[i]["statements"]
    lines[j:j + (1 if on else 2)] = [INPUT, GUARD] if on else [BASE]
    event = SHOW if on else HIDE
    groups[k]["statements"] = event
    ops += [{"op":"replace", "path":path + f"{i}/statements", "value":lines},
            {"op":"replace", "path":path + f"{k}/statements", "value":event}]
    return ops, new


def change_provider(doc, info, on):
    new = copy.deepcopy(doc["spec"])
    items, env, pos = identities(new)
    ops = test_ops(doc)
    need(len(info["maps"]) == 2 and {r["id"] for r in info["maps"]} == set(IDS), "Invalid mapping record.")
    for i, item in enumerate(items):
        row = next(x for x in info["maps"] if x["id"] == item["name"])
        j, prev, clone = row["index"], row["previous"], row["clone"]
        need(type(j) is int and 0 <= j < len(item["configMaps"]) and SAFE_NAME.fullmatch(prev)
             and re.fullmatch(r"oss-capture-" + row["id"] + "-[a-f0-9]{12}", clone)
             and item["configMaps"][j] == (prev if on else clone), "Active ConfigMap changed. Inspect the live source.")
        item["configMaps"][j] = clone if on else prev
        ops.append({"op":"replace", "path":f"/spec/nemoConfigs/{i}/configMaps/{j}", "value":item["configMaps"][j]})
    old = info["previous_env"]
    need(old in (None, "0", "false"), "Unexpected prior capture environment flag.")
    if on and old is None:
        need(pos is None and "env" in new and isinstance(new["env"], list), "Unexpected NeMo environment.")
        entry = {"name":ENV, "value":"true"}
        new["env"].append(entry)
        ops.append({"op":"add","path":"/spec/env/-","value":entry})
    else:
        need(pos is not None and env[pos]["value"] == (old if on else "true"), "Capture flag drift.")
        if not on and old is None:
            del env[pos]
            ops.append({"op":"remove","path":f"/spec/env/{pos}"})
        else:
            env[pos]["value"] = "true" if on else old
            ops.append({"op":"replace","path":f"/spec/env/{pos}/value","value":env[pos]["value"]})
    return ops, new


def desired(c, nm, catalog_ns):
    spec = nm["spec"]
    groups, env, pos = identities(spec)
    data = {x["name"]: x.get("value") for x in env}
    need(data.get("OTEL_SERVICE_NAME") == "oss-nemo" and data.get("OTEL_TRACES_EXPORTER") == "otlp" and
         data.get("OTEL_EXPORTER_OTLP_ENDPOINT") == "https://oss-nemo-otlp.nemo-observe.svc:4317"
         and data.get("OTEL_EXPORTER_OTLP_PROTOCOL") == "grpc"
         and data.get("OTEL_EXPORTER_OTLP_CERTIFICATE")
         and not any(k in data for k in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_INSECURE"))
         and data.get("OTEL_EXPORTER_OTLP_INSECURE", "false").lower() in ("0", "false"),
         "Expected the existing TLS-protected oss-nemo OTLP collector and no trace override.")
    need(pos is None or data[ENV] in ("0", "false"), "Source capture flag is not disabled.")
    records, clones = zip(*(source(c, group, catalog_ns) for group in groups))
    return {"maps": list(records), "previous_env": data.get(ENV)}, clones


def valid_clone(live, clone):
    need(live.get("immutable") is True and live.get("data") == clone["data"] and not live.get("binaryData")
         and live["metadata"].get("labels", {}).get(KEY) == OWNER, "Existing capture ConfigMap differs. Stop.")


def create(c, cm, dry):
    args = ["create", "-n", NS, "-f", "-", "-o", "json"]
    if dry:
        args.append("--dry-run=server")
    valid_clone(json.loads(c.run(*args, stdin=json.dumps(cm))), cm)


def guard(doc):
    return doc["metadata"]["uid"], sha(doc["spec"])


def grant(a, tag):
    need(a.lab_only, "Native capture can expose unmasked history of every client. Use --lab-only only after isolation.")
    if not a.apply:
        print("Preview only. Reviewed plan code", tag)
        return False
    need(a.confirm == tag, "Missing or stale plan code. Preview again.")
    return True


def preflight(c, target, pair):
    ops, spec = pair
    result = c.patch(target, ops, True)
    need(result["spec"] == spec, "Server altered proposed spec. No write for this target.")


def commit(c, target, pair):
    ops, spec = pair
    result = c.patch(target, ops, False)
    current = c.get(*target)
    need(current["spec"] == spec == result["spec"] and current["metadata"]["uid"] == ops[0]["value"],
         "Readback mismatch. Inspect the live resource before doing anything else.")


def reverse_plan(c, state, collector_only=False):
    need(state["version"] == 1 and state["server"] == c.server, "Wrong backup or cluster.")
    changes = []
    for key, target in (("collector", COL), ("provider", NEMO)):
        if collector_only and key == "provider":
            continue
        before = state[key]
        current = c.get(*target)
        uid, spec = guard(current)
        need(uid == before["uid"], "UID changed. Review the resource owner.")
        if spec == before["before"]:
            print(key, "already at original spec")
            continue
        need(spec == before["after"], "Spec drift on " + key + ". Avoid overwriting another change.")
        pair = change_collector(current, False) if target == COL else change_provider(current, state["info"], False)
        need(sha(pair[1]) == before["before"], "Rollback record does not reconstruct the original spec.")
        preflight(c, target, pair)
        changes.append((target, pair))
    return changes


def disable(c, a):
    f = Path(a.state)
    need(f.is_file() and f.stat().st_size <= 16384, "Specify the private native enable record.")
    state = json.loads(f.read_text())
    pending = reverse_plan(c, state, a.collector_only)
    if not pending:
        return 0
    tag = sha(["disable", state, [t[2] for t, _ in pending]])[:16]
    print("Restore original fields on", ", ".join(t[2] for t, _ in pending))
    if not a.apply:
        print("Preview only. Reviewed plan code", tag)
        return 0
    need(a.confirm == tag, "Missing or stale rollback code.")
    for target, pair in pending:
        commit(c, target, pair)
    if a.collector_only:
        print("Collector privacy rules restored. NeMo may still emit content. Keep the lab isolated until verified.")
    else:
        print("Restored the original specs. Verify reconciliation. Stored traces remain subject to Tempo retention.")
    return 0


def runtime(c, nm):
    ns = nm.get("status", {}).get("workloadNamespace")
    need(ns in (NS, "redhat-ai-gateway-infra"), "Unknown workload namespace. Verify the actual provider.")
    deployments = [c.get("deployments.apps", ns, key, optional=True) for key in
                   ("models-as-a-service-oss-nemo", "oss-nemo")]
    deployments = [d for d in deployments if d]
    need(len(deployments) == 1, "Cannot identify one serving deployment.")
    dep = deployments[0]
    containers = dep["spec"]["template"]["spec"]["containers"]
    matches = [x for x in containers if "nemo" in x["name"].lower() or "nemo" in x["image"].lower()]
    need(len(matches) == 1, "Cannot identify one NeMo serving container.")
    script = """import importlib.metadata as m,json
d=m.distribution("nemoguardrails")
keys=("enable_content_capture","guardrails.request.input","guardrails.rail.input","guardrails.user_message")
seen={k:False for k in keys}
for p in d.files or []:
    if str(p).startswith("nemoguardrails/") and p.suffix==".py":
        f=d.locate_file(p)
        if f.is_file() and f.stat().st_size < 2000000:
            text=f.read_text(encoding="utf-8",errors="ignore")
            for k in keys:
                seen[k] = seen[k] or (k in text)
print(json.dumps([d.version,seen]))"""
    result = c.run("exec", "-n", ns, "deployment/" + dep["metadata"]["name"], "-c", matches[0]["name"],
                   "--", "python", "-B", "-c", script)
    version, seen = json.loads(result)
    need(re.fullmatch("[0-9a-zA-Z_.+-]{1,80}", version), "Unexpected runtime version.")
    print("NeMo version", version, "| source markers only, no proof of live emission")
    for key in ("enable_content_capture", "guardrails.request.input", "guardrails.rail.input", "guardrails.user_message"):
        print(" ", key, "present" if seen.get(key) is True else "unconfirmed")


def run(c, a):
    if a.action == "disable":
        return disable(c, a)
    nm, col = c.get(*NEMO), c.get(*COL)
    configs, env, pos = identities(nm["spec"])
    print("Provider", NEMO[2], "workload namespace", nm.get("status", {}).get("workloadNamespace", "unknown"))
    for item in configs:
        maps = item["configMaps"]
        need(all(isinstance(v, str) and SAFE_NAME.fullmatch(v) for v in maps), "Unknown configuration layout.")
        print(" ", item["name"], "sources", ", ".join(maps))
    flag = "unset" if pos is None else ("on" if env[pos]["value"] in ("1", "true") else "off or other")
    print("NeMo content environment override", flag)
    mode = collector(col["spec"])[-1]
    print("Collector", "input fields allowed" if mode else "metadata only")
    if a.action == "check":
        if a.runtime:
            runtime(c, nm)
        print("Inspect actual span fields with verify.py --content nemo. Configuration alone cannot prove emission.")
        return 0
    need(not mode, "Collector already allows input fields. Use the current enable record for disable.")
    need(a.lab_only, "Confirm synthetic-only traffic and trusted tenant access before preparing native content.")
    need(re.fullmatch("[a-z0-9][a-z0-9-]{0,61}[a-z0-9]", a.catalog_namespace), "Unexpected catalog namespace.")
    info, clones = desired(c, nm, a.catalog_namespace)
    pending = []
    for cm in clones:
        key = cm["metadata"]["name"]
        active = c.get("configmaps", NS, key, optional=True)
        if not active:
            pending.append(cm)
        else:
            valid_clone(active, cm)
        print(" ", key, "create" if not active else "existing copy verified")
    if a.action == "prepare":
        if not pending:
            print("Both isolated lab copies already exist. No changes.")
            return 0
        for cm in pending:
            create(c, cm, True)
        code = sha(["prepare", c.server, guard(nm), guard(col), pending])[:16]
        if grant(a, code):
            need(guard(c.get(*NEMO)) == guard(nm), "Provider changed. Preview again.")
            for cm in pending:
                create(c, cm, False)
            print("Prepared inactive, immutable copies. Original maps and live references are unchanged.")
        return 0
    need(not pending, "First preview and apply prepare to create the two inactive copies.")
    need(not Path(a.state).exists(), "Use an unused private state path.")
    changes = [(NEMO, change_provider(nm, info, True)), (COL, change_collector(col, True))]
    record = {"version": 1, "server": c.server, "info": info}
    for key, old, (target, pair) in zip(("provider", "collector"), (nm, col), changes):
        preflight(c, target, pair)
        record[key] = {"uid": old["metadata"]["uid"], "before": sha(old["spec"]), "after": sha(pair[1])}
    print("Change two config references and one NeMo capture flag. Preserve selected input fields in transform/privacy.")
    print("Both deployments can restart. ALL callers may expose raw prompts and chat history.")
    if not grant(a, sha(["enable", record])[:16]):
        return 0
    with open(a.state, "x", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    try:
        for target, pair in changes:
            commit(c, target, pair)
    except (Exception, KeyboardInterrupt):
        print("Interrupted. Inspecting the exact saved states to undo partial enable.", file=sys.stderr)
        try:
            for target, pair in reverse_plan(c, record):
                commit(c, target, pair)
            print("Original specifications confirmed. Verify rollouts.", file=sys.stderr)
        except (Exception, KeyboardInterrupt):
            print("Recovery incomplete. Keep the lab isolated. Preview disable with the same state file now.", file=sys.stderr)
        raise
    print("Desired fields confirmed on the API. Check both rollouts and fresh synthetic traces.")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", required=True)
    check = sub.add_parser("check", allow_abbrev=False)
    check.add_argument("--runtime", action="store_true", help="Inspect package capabilities using an optional oc exec")
    for cmd in ("prepare", "enable", "disable"):
        q = sub.add_parser(cmd, allow_abbrev=False)
        q.add_argument("--server", required=True, help="Independently verified HTTPS cluster API URL")
        if cmd == "disable":
            q.add_argument("--collector-only", action="store_true", help="Emergency privacy restore if the NeMo spec drifted")
        if cmd != "disable":
            q.add_argument("--catalog-namespace", default="redhat-ods-applications")
            q.add_argument("--lab-only", action="store_true",
                           help="I verified exclusive synthetic traffic, authorized access and retention")
        if cmd != "prepare":
            q.add_argument("--state", required=True, help="New private rollback record for enable, saved record for disable")
        q.add_argument("--apply", action="store_true")
        q.add_argument("--confirm", help="Code from this exact preview")
    a = p.parse_args(argv)
    old = os.umask(0o077)
    try:
        return run(Cluster(getattr(a, "server", None)), a)
    except Stop as exc:
        print("Stopped.", exc, file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print("Stopped. Inspect live state, CLI access, schema and local paths. Sensitive details withheld.", file=sys.stderr)
    finally:
        os.umask(old)
    return 1


if __name__ == "__main__":
    sys.exit(main())
