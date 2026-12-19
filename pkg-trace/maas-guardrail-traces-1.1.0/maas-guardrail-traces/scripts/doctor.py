#!/usr/bin/env python3
"""Inspect the default-tenant rail path and preview one bounded repair."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from cluster import Cluster, Stop, need

NS = "models-as-a-service"
INGRESS = "openshift-ingress"
MODEL = "gpt-oss-20b"
POLICY = "oss-checks"
PROVIDER = "oss-nemo"
PII, INJ = "pii", "prompt-injection"
CFG = {PII: "default-pii", INJ: "default-injection"}
PLAN = "maassubscriptions.maas.opendatahub.io"
OBJECTS = {
    "tenant": ("aitenants.maas.opendatahub.io", "ai-tenants", NS),
    "config": ("maastenantconfigs.maas.opendatahub.io", NS, "default-tenant"),
    "free": (PLAN, NS, MODEL + "-free"),
    "premium": (PLAN, NS, MODEL + "-premium"),
    "model": ("maasmodelrefs.maas.opendatahub.io", "llm", MODEL),
    "policy": ("aiguardrails.aigateway.opendatahub.io", NS, POLICY),
    "nemo": ("nemoguardrails.trustyai.opendatahub.io", NS, PROVIDER),
    "gateway": ("gateways.gateway.networking.k8s.io", INGRESS, "maas-default-gateway"),
}
FIXES = {"pii": "tenant", "injection": "premium", "timeout": "policy", "tracecontext": "nemo"}
TRACE_FIX = {"none": "tracecontext", "baggage": "tracecontext,baggage"}


def propagation(spec):
    items = [(i, v) for i, v in enumerate(spec.get("env") or []) if v.get("name") == "OTEL_PROPAGATORS"]
    if not items:
        return None, "no explicit override"
    if len(items) != 1 or set(items[0][1]) != {"name", "value"}:
        return None, "ambiguous"
    i, entry = items[0]
    value = entry.get("value") or ""
    if value in TRACE_FIX:
        return i, "explicitly missing tracecontext"
    if "tracecontext" in value.lower().split(","):
        return i, "tracecontext configured"
    return None, "custom value, inspect locally"


def sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_all(c):
    return {key: c.get(*target) for key, target in OBJECTS.items()}


def current_condition(doc, kind):
    for cond in doc.get("status", {}).get("conditions", []):
        if cond["type"] == kind:
            observed = cond.get("observedGeneration")
            if observed is not None and observed != doc["metadata"].get("generation"):
                return "stale"
            return cond.get("status", "unknown")
    return "unknown"


def model_slot(plan):
    matches = [i for i, item in enumerate(plan["spec"].get("modelRefs", []))
               if item.get("name") == MODEL and item.get("namespace") == "llm"]
    need(len(matches) == 1, "Require a single llm/gpt-oss-20b entry on each subscription.")
    return matches[0]


def selected(items):
    need(items is None or isinstance(items, list), "Unknown guardrail binding layout.")
    rails = set()
    extra = False
    for item in items or []:
        ref = item.get("ref", {})
        checks = item.get("checks")
        if (ref.get("name") != POLICY or (ref.get("namespace") or NS) != NS or
                (checks is not None and not isinstance(checks, list))):
            extra = True
            continue
        if not checks:
            rails.update(CFG)
        else:
            rails.update(set(checks) & set(CFG))
            extra |= bool(set(checks) - set(CFG))
    return rails, extra


def duration_ms(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:\d+(?:\.\d+)?(?:ms|s|m|h))+", value):
        return None
    return sum(float(n) * {"h": 3600000, "m": 60000, "s": 1000, "ms": 1}[scale]
               for n, scale in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", value))


def inspect(docs):
    """Report declarations separately from operational and authorization evidence."""
    blockers = []
    def verify(ok, why):
        if not ok:
            blockers.append(why)
    s = {k: d["spec"] for k, d in docs.items()}
    status = {k: d.get("status", {}) for k, d in docs.items()}
    gateway = status["tenant"].get("gatewayRef") or {}
    verify(gateway.get("name") == "maas-default-gateway" and gateway.get("namespace") == INGRESS
           and status["tenant"].get("tenantNamespace", NS) == NS, "Tenant gateway or namespace mismatch.")
    listeners = [l.get("hostname") for l in s["gateway"].get("listeners", []) if
                 l.get("protocol") == "HTTPS" and l.get("port") == 443 and
                 re.fullmatch(r"[a-z0-9.-]+", str(l.get("hostname") or ""))]
    verify(bool(listeners), "No exact HTTPS listener on port 443.")
    print("Default gateway HTTPS listeners", ", ".join(listeners) or "unconfirmed")
    verify(status["model"].get("resolvedTenantRef") == NS and status["model"].get("phase") == "Ready",
           "Model reference must be Ready and resolve to models-as-a-service.")
    verify(s["model"].get("modelRef", {}).get("kind") == "LLMInferenceService"
           and s["model"]["modelRef"].get("name") == MODEL, "Unexpected model backend.")
    verify(all(status[p].get("phase") == "Active" for p in ("free", "premium")),
           "Both subscriptions must be Active.")
    provider = s["policy"].get("provider", {})
    ref = provider.get("nemo", {}).get("ref", {})
    verify(ref.get("name") == PROVIDER and (ref.get("namespace") or NS) == NS,
           "Policy does not reference the local oss-nemo.")
    checks = s["policy"].get("checks", [])
    configs = s["nemo"].get("nemoConfigs", [])
    verify(s["nemo"].get("aiGatewayMode") is True and len(configs) == 2 and
           {item["name"] for item in configs} == set(CFG.values()), "Unexpected NeMo gateway mode or configs.")
    verify(len(checks) == 2 and {a["name"] for a in checks} == set(CFG),
           "Require both named checks in oss-checks.")
    for chk in checks:
        phases = chk.get("phases") or []
        verify(chk.get("configId") == CFG.get(chk["name"]) and "Input" in phases,
               "Check configId or Input phase differs.")
        verify("Output" not in phases or (chk["name"] == PII and
               (s["config"].get("apiTranslation") or {}).get("enabled") is False),
               "Review Output phase compatibility and translation.")
    accepted = current_condition(docs["policy"], "Accepted")
    verify(accepted == "True", "AIGuardrail Accepted is not current and True.")
    ready = current_condition(docs["nemo"], "DeploymentReady")
    verify(ready == "True" or (ready == "unknown" and status["nemo"].get("phase") in ("Ready", "Running")),
           "NeMo readiness is not confirmed.")
    print("NeMo spec OTEL_PROPAGATORS", propagation(s["nemo"])[1])
    env = {item.get("name"): item.get("value") for item in (s["nemo"].get("env") or [])}
    if (env.get("OTEL_SDK_DISABLED") or "").lower() == "true" or env.get("OTEL_TRACES_EXPORTER") == "none":
        verify(False, "NeMo trace export explicitly disabled. Review the source with the provider owner.")
    base_ms = duration_ms(provider.get("timeout"))
    verify(bool(base_ms), "Unsupported or absent per-provider timeout.")
    print("Policy Accepted", accepted, "| NeMo DeploymentReady", ready, "| provider timeout ms", base_ms)
    if base_ms and base_ms < 17600:
        print("HINT  Timeout below the reported 17.6 s direct PII call. Compare cold and warm gateway tests.")
    roles = {k: s[k].get("guardrails") for k in ("tenant", "config", "free", "premium")}
    for plan in ("free", "premium"):
        entry = s[plan]["modelRefs"][model_slot(docs[plan])]
        roles[plan + ".model"] = entry.get("guardrails")
    verify(not s["model"].get("guardrails"), "Review additional MaaSModelRef guardrails in the model namespace.")
    chosen = {}
    for place, entries in roles.items():
        names, extra = selected(entries)
        verify(not extra, "Unfamiliar guardrails at " + place + ". Resolve manually.")
        chosen[place] = names
        print("Declared", place, ", ".join(sorted(names)) or "none", "+ other" if extra else "")
    shared = chosen["tenant"] | chosen["config"]
    free = shared | chosen["free"] | chosen["free.model"]
    premium = shared | chosen["premium"] | chosen["premium.model"]
    verify(INJ not in free, "Free already has prompt injection. No protections will be removed.")
    verify(INJ not in chosen["premium"], "Injection is plan-wide. Review the intended per-model scope.")
    verify(not ((free | premium) - shared - {INJ}), "Subscription PII requires manual scope review.")
    needs = []
    if PII not in shared:
        needs.append("pii")
    if INJ not in premium:
        needs.append("injection")
    for p, checks in (("Free", free), ("Premium", premium)):
        print("Combined oss-checks", p, ", ".join(sorted(checks)) or "none")
    for msg in blockers:
        print("REVIEW", msg)
    for item in needs:
        print("MISSING", item, "binding")
    return blockers, needs


def compare_times(path, policy):
    from verify import load_file, validate
    rows = validate(load_file(path, 32768))
    limit = duration_ms(policy["spec"]["provider"]["timeout"])
    print("Chat wall time includes routing, checks and inference. Provider timeout covers one call.")
    review = False
    for row in rows:
        elapsed = (row["end_ns"] - row["start_ns"]) / 1e6
        suspect = (limit and row["http"] in (500, 502, 503, 504) and elapsed >= .9 * limit)
        print(" ", row["plan"], row["case"], "HTTP", row["http"], "elapsed ms", round(elapsed),
              "compare with provider timeout logs" if suspect else "")
        review |= bool(suspect or row["http"] == 0 or row["http"] >= 500)
    return review


def observe(c, logs):
    flag = False
    for ns, kind, key in [(INGRESS, "deployments.apps", "payload-processing"),
                           ("nemo-observe", "deployments.apps", "oss-nemo-traces-collector"),
                           ("nemo-observe", "tempomonolithics.tempo.grafana.com", "nemo")]:
        try:
            resource = c.get(kind, ns, key)
            if kind == "deployments.apps":
                status = resource.get("status", {})
                desired = resource.get("spec", {}).get("replicas", 1)
                healthy = (desired > 0 and status.get("availableReplicas", 0) >= desired and
                           status.get("updatedReplicas") == desired and status.get("replicas") == desired
                           and status.get("observedGeneration") == resource["metadata"].get("generation"))
                flag |= not healthy
                print(key, "rollout complete" if healthy else "check rollout")
            else:
                multi = resource["spec"].get("multitenancy", {})
                ok = multi.get("mode") == "openshift" and multi.get("enabled") is True and any(
                    t.get("tenantName") == "nemo-guardrails" for t in multi.get("authentication", []))
                flag |= not ok
                print("Tempo tenant", "configured" if ok else "unconfirmed")
        except Stop as exc:
            flag = True
            print("REVIEW", exc)
    try:
        text = c.get("configmaps", INGRESS, "payload-processing-plugins").get("data", {}).get("extproc.yaml", "")
        print("Generated filter hints only. Other tenants can share this file.")
        for term in ("ai_guardrails", *CFG.values()):
            found = bool(re.search(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", text))
            flag |= not found
            print(" ", term, "present" if found else "not detected")
        values = re.findall(r'\btimeout_ms:\s*([0-9]{1,9})\b', text)
        print("Generated timeout_ms values across filters", sorted(set(map(int, values)))[:12])
    except Stop as exc:
        print("REVIEW", exc)
        flag = True
    if logs:
        try:
            raw = c.run("logs", "deployment/payload-processing", "-n", INGRESS, "--all-containers=true",
                        "--tail=400", "--limit-bytes=524288", "--since=10m")
            lines = [x.lower() for x in raw.splitlines() if "guardrail" in x.lower()]
            print("Shared recent guardrail log lines. Counts cannot identify a request.")
            for tag, regex in (("timeout", r"timed? ?out|timeout|deadline exceeded"), ("redaction", "redact"),
                               ("block", "block|reject"), ("error", "error|failure")):
                print(" ", tag, sum(bool(re.search(regex, x)) for x in lines))
        except Stop as exc:
            print("Log counts unavailable.", exc)
            flag = True
    return flag


def spec_generation(docs):
    return sha({k: [d["metadata"]["uid"], d["spec"]] for k, d in docs.items()})


def original(doc, choice):
    if choice == "tracecontext":
        index, _ = propagation(doc["spec"])
        need(index is not None, "No unambiguous literal OTEL_PROPAGATORS setting. Leave defaults untouched.")
        return doc["spec"]["env"][index], "value", "/spec/env/%d/value" % index
    if choice == "timeout":
        return doc["spec"]["provider"], "timeout", "/spec/provider/timeout"
    if choice == "pii":
        return doc["spec"], "guardrails", "/spec/guardrails"
    i = model_slot(doc)
    return doc["spec"]["modelRefs"][i], "guardrails", "/spec/modelRefs/%d/guardrails" % i


def binding(choice):
    return [{"ref": {"name": POLICY}, "checks": [PII if choice == "pii" else INJ]}]


def build(doc, choice, seconds=None, undo=None):
    """Allow only a single named addition, a bounded timeout increase, or its exact inverse."""
    metadata = doc["metadata"]
    desired = copy.deepcopy(doc)
    parent, key, path = original(desired, choice)
    old = parent.get(key)
    ops = [{"op": "test", "path": "/metadata/" + k, "value": metadata[k]} for k in ("uid", "resourceVersion")]
    if key in parent:
        ops.append({"op": "test", "path": path, "value": old})
    if undo is None:
        if choice == "tracecontext":
            need(old in TRACE_FIX, "Only an explicit none or baggage override can be corrected.")
            new = TRACE_FIX[old]
        elif choice == "timeout":
            ms = duration_ms(old)
            need(type(seconds) is int and 1 <= seconds <= 59 and ms and ms < 1000 * seconds,
                 "Supply --seconds 1..59 above the live duration, only for a confirmed timeout.")
            new = str(seconds) + "s"
        else:
            need(key not in parent or old == [], "Target guardrails already populated. Never replace existing checks.")
            new = binding(choice)
        inverse = {"choice": choice, "uid": metadata["uid"], "previous": old, "was_absent": key not in parent,
                   "installed": new}
    else:
        need(undo["uid"] == metadata["uid"] and undo["post_spec"] == sha(doc["spec"])
             and undo["installed"] == old and undo["choice"] == choice, "Resource changed. Stop and compare live state.")
        new = undo["previous"]
        if choice == "tracecontext":
            need(new in TRACE_FIX and old == TRACE_FIX[new] and undo["was_absent"] is False,
                 "Invalid propagator rollback.")
        elif choice == "timeout":
            prior_ms, now_ms = duration_ms(new), duration_ms(old)
            need(prior_ms and now_ms and prior_ms < now_ms <= 59000 and undo["was_absent"] is False,
                 "Unexpected timeout rollback.")
        else:
            need(old == binding(choice) and ((undo["was_absent"] is True and new is None) or
                 (undo["was_absent"] is False and new == [])), "Unexpected binding rollback.")
        inverse = None
    if new is None:
        ops.append({"op": "remove", "path": path})
        del parent[key]
    else:
        ops.append({"op": "replace" if key in parent else "add", "path": path, "value": new})
        parent[key] = new
    if inverse:
        inverse["post_spec"] = sha(desired["spec"])
    return ops, desired["spec"], inverse


def action(a, c, docs):
    blockers, missing = inspect(docs)
    if a.action == "check":
        flags = observe(c, a.logs)
        flags |= propagation(docs["nemo"]["spec"])[1] in ("explicitly missing tracecontext", "ambiguous", "custom value, inspect locally")
        if a.run:
            flags |= compare_times(a.run, docs["policy"])
        print("Resource checks only. Use a fresh probe and match its trace IDs in Tempo.")
        return 2 if flags or blockers or missing else 0
    if a.action == "repair":
        need(not blockers, "Resolve REVIEW findings before a repair.")
        undo, choice = None, a.choice
        need(choice == "tracecontext" or not a.confirmed_extraction, "Wrong confirmation for this repair.")
        if choice == "tracecontext":
            need(a.confirmed_extraction and not missing and not a.confirmed_timeout and a.seconds is None,
                 "Verify incoming context at NeMo and SDK support before an extraction repair.")
        elif choice == "timeout":
            need(not missing and a.confirmed_timeout, "Confirm actual gateway timeout evidence before adjusting duration.")
        else:
            need(choice in missing and a.seconds is None and not a.confirmed_timeout,
                 "Only a missing target binding may be added.")
            if choice == "injection":
                need("pii" not in missing, "Restore and verify shared PII first.")
    else:
        path = Path(a.from_file)
        need(path.is_file() and path.stat().st_size <= 4096, "Use a private rollback record.")
        undo = json.loads(path.read_text())
        choice = undo["choice"]
        need(choice in FIXES and undo["server"] == c.server, "Wrong rollback target.")
        print("WARNING  This may remove a protection added by this tool. Review governance before reverting.")
    target = FIXES[choice]
    obj = OBJECTS[target]
    ops, wanted, inverse = build(docs[target], choice, getattr(a, "seconds", None), undo)
    if inverse:
        inverse["server"] = c.server
    signature = spec_generation(docs)
    code = sha([c.server, a.action, signature, obj, ops[-1]])[:16]
    print("Target", obj[1] + "/" + obj[2], "on", c.server)
    print("Proposed operation", json.dumps(ops[-1], sort_keys=True))
    print("Scope", {"injection": "GPT-OSS Premium only", "timeout": "all consumers of oss-checks",
                    "pii": "all default-tenant inference requests",
                    "tracecontext": "shared NeMo workload rollout, possible fail-closed downtime"}[choice])
    need(c.patch(obj, ops, True)["spec"] == wanted, "Server dry run differed from the expected spec.")
    if not a.apply:
        print("Server preview only. No changes. Plan code", code)
        return 0
    need(a.confirm == code, "Preview first. A valid current --confirm code is required.")
    fresh = read_all(c)
    need(spec_generation(fresh) == signature, "Dependencies changed. Preview again.")
    if inverse:
        pending, gaps = inspect(fresh)
        need(not pending and gaps == missing, "Status changed before write. Recheck readiness.")
    if inverse:
        need(a.backup, "Provide a new private --backup file for rollback.")
        with open(a.backup, "x", encoding="utf-8") as handle:
            json.dump(inverse, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
    result = c.patch(obj, ops, False)
    live = c.get(*obj)
    need(result["spec"] == wanted == live["spec"] and live["metadata"]["uid"] == docs[target]["metadata"]["uid"],
         "Readback differed. Do not reapply. Inspect resource and owner.")
    print("API write confirmed. Wait for controller reconciliation and previous pods to exit.")
    print("Repeat check, probe and trace verification before declaring recovery.")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", required=True)
    chk = sub.add_parser("check", allow_abbrev=False)
    chk.add_argument("--run", help="Compare probe wall times to the provider timeout")
    chk.add_argument("--logs", action="store_true", help="Count recent log patterns in memory")
    for verb in ("repair", "rollback"):
        cmd = sub.add_parser(verb, allow_abbrev=False)
        cmd.add_argument("--server", required=True, help="Independently verified HTTPS OpenShift API URL")
        cmd.add_argument("--apply", action="store_true", help="Persist previewed operation")
        cmd.add_argument("--confirm", help="Exact plan code")
        if verb == "repair":
            cmd.add_argument("choice", choices=FIXES)
            cmd.add_argument("--seconds", type=int, help="Explicit new timeout in seconds (1..59)")
            cmd.add_argument("--confirmed-extraction", action="store_true",
                             help="Confirmed incoming traceparent and compatible NeMo server extraction")
            cmd.add_argument("--confirmed-timeout", action="store_true", help="Confirmed real provider timeout")
            cmd.add_argument("--backup", help="Exclusive undo file required when persisting a repair")
        else:
            cmd.add_argument("--from-file", required=True)
    a = p.parse_args(argv)
    previous = os.umask(0o077)
    try:
        c = Cluster(getattr(a, "server", None))
        return action(a, c, read_all(c))
    except Stop as e:
        print("Stopped.", e, file=sys.stderr)
    except FileExistsError:
        print("Backup exists. Choose a fresh location.", file=sys.stderr)
    except (KeyboardInterrupt, Exception):
        print("Stopped. Verify input, API shape and live state before retry. Raw cluster data withheld.", file=sys.stderr)
    finally:
        os.umask(previous)
    return 1


if __name__ == "__main__":
    sys.exit(main())
