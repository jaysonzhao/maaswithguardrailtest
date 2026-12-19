#!/usr/bin/env python3
"""Inspect OpenShift AI's installed LLM tabs. Repair only confirmed dashboard drift."""
import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import prom

DASH = "persesdashboards.perses.dev"
DATA = "persesdatasources.perses.dev"
DSCI = "dscinitializations.dscinitialization.opendatahub.io"
NSPARAM = "${namespace:queryparam}"
TABS = ("utilization", "traffic", "performance")
MACRO = re.compile(r'\$(?:\{([a-zA-Z_]\w*)(?::[^}]*)?\}|([a-zA-Z_]\w*))')
VARIABLE_FIELDS = ("allowMultiple", "allowAllValue", "defaultValue", "customAllValue")
NAME = re.compile(r"[a-z0-9](?:[.a-z0-9-]{0,251}[a-z0-9])?")

class Stop(Exception):
    pass


def require(cond, detail):
    if not cond:
        raise Stop(detail)


def name(text):
    require(isinstance(text, str) and NAME.fullmatch(text), "Invalid Kubernetes resource name.")
    return text


def display(text):
    return re.sub(r"[^a-zA-Z0-9 ._()/:+~-]", "?", str(text))[:96]


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def readfile(path):
    path = Path(path)
    require(path.is_file() and path.stat().st_size < 8_000_000, "Expected a local JSON file under 8 MB.")
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(obj, dict), "Expected a JSON object.")
    return obj


def save(path, obj):
    with open(path, "x", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def oc(*args, stdin=None):
    try:
        run = subprocess.run(["oc", "--request-timeout=25s", *args], input=stdin, text=True,
                             capture_output=True, timeout=45, check=False)
    except FileNotFoundError:
        raise Stop("Install oc and log in first.") from None
    except subprocess.TimeoutExpired:
        raise Stop("oc timed out. For interrupted writes check the live resource before retrying.") from None
    if run.returncode:
        known = ("Forbidden", "Unauthorized", "NotFound", "Conflict", "doesn't have a resource type",
                 "connection refused", "x509", "Invalid", "not found", "timed out", "test failed")
        reason = next((v for v in known if v.lower() in run.stderr.lower()), "oc failed")
        raise Stop(reason + ". Inspect permissions, API availability, context or admission locally.")
    return run.stdout.strip()


class Cluster:
    def __init__(self):
        self.context = oc("config", "current-context")
        require(self.context, "Set the current oc context.")
        self.args = ["--context", self.context]

    def pin(self, expected):
        require(expected.startswith("https://") and "@" not in expected and
                expected == oc(*self.args, "whoami", "--show-server"),
                "Server mismatch. Verify the intended HTTPS API URL independently.")
        insecure = oc(*self.args, "config", "view", "--minify", "-o",
                      'jsonpath={.clusters[0].cluster.insecure-skip-tls-verify}')
        require(insecure.lower() in ("", "false"), "Use a trusted API CA for repair.")
        self.args.extend(["--server", expected, "--insecure-skip-tls-verify=false"])

    def get(self, resource, ns=None, obj=None):
        args = ["get", resource]
        if obj:
            args.append(name(obj))
        if ns:
            args.extend(["-n", name(ns)])
        value = json.loads(oc(*self.args, *args, "-o", "json"))
        return value if obj else value["items"]

    def patch(self, ns, obj, operations, dry):
        args = ["patch", DASH, name(obj), "-n", name(ns), "--type=json", "--patch-file=/dev/stdin",
                "-o", "json"]
        if dry:
            args.append("--dry-run=server")
        return json.loads(oc(*self.args, *args, stdin=json.dumps(operations)))


def body(doc):
    base = doc.get("spec") or {}
    config = base.get("config") or {}
    for data, path in ((base, ("spec",)), (config, ("spec", "config")),
                       (config.get("spec") or {}, ("spec", "config", "spec"))):
        if isinstance(data.get("panels"), dict):
            return data, path
    return base, ("spec",)


def tab(doc):
    view, _ = body(doc)
    for value in (view.get("display", {}).get("name", ""), doc["metadata"]["name"]):
        norm = re.sub("[^a-z]", "", str(value).lower()).replace("utilisation", "utilization")
        for key in TABS:
            if "llm" + key in norm:
                return key
    return None


def variables(view):
    result = {}
    for i, var in enumerate(view.get("variables") or []):
        spec = var.get("spec", {})
        key = spec.get("name")
        if key:
            require(key not in result, "Duplicate dashboard variable name. Compare the managed source.")
            result[key] = (i, var)
    return result


def plugin(query):
    return query.get("spec", {}).get("plugin", {})


def datasource(pl):
    ds = pl.get("spec", {}).get("datasource") or {}
    if isinstance(ds, str):
        return ds
    return ds.get("name") or "(default)"


def refs(text):
    return {a or b for a, b in MACRO.findall(str(text)) if not (a or b).startswith("__")}


def fields(doc):
    view, base = body(doc)
    for pid, panel in (view.get("panels") or {}).items():
        spec = panel.get("spec", {})
        title = spec.get("display", {}).get("name", pid)
        for i, query in enumerate(spec.get("queries") or []):
            pl = plugin(query)
            path = base + ("panels", pid, "spec", "queries", i, "spec", "plugin", "spec", "query")
            yield path, title, pl, pl.get("spec", {}).get("query")


def ptr(path):
    return "/" + "/".join(str(s).replace("~", "~0").replace("/", "~1") for s in path)


def conditions(doc):
    return {display(c.get("type")): display(c.get("status")) for c in doc.get("status", {}).get("conditions", [])
            if re.search("ready|availab|degraded|monitoring|perses|prometheus", c.get("type", ""), re.I)}


def describe_ds(doc):
    s = doc.get("spec") or {}
    c = s.get("config") or {}
    block = c.get("spec") or c or s
    pl = block.get("plugin") or s.get("plugin") or {}
    if not pl:
        pl = c if "kind" in c else s
    sub = pl.get("spec") or {}
    qp = next((o["queryParams"] for o in (sub, block, c, s) if isinstance(o.get("queryParams"), dict)), {})
    param = qp.get("namespace")
    return {"name": display(doc["metadata"]["name"]), "kind": display(pl.get("kind", "unknown")),
            "restricted_hint": "prometheus-restricted" in json.dumps(c or s).lower(),
            "default": any(o.get("default") is True for o in (s, block, c)),
            "namespace_param": "absent" if param is None else ("queryparam" if param == NSPARAM else "other"),
            "conditions": conditions(doc)}


def describe(doc, ds, local):
    meta = doc["metadata"]
    key = meta["name"]
    view, _ = body(doc)
    mapping = variables(view)
    issues = []
    rows = []
    used = set()
    sources = set()
    var_sources = set()
    varinfo = {}
    for v, (_, item) in mapping.items():
        pl = plugin(item)
        varinfo[display(v)] = {"kind": display(pl.get("kind", item.get("kind"))),
                               "source": display(datasource(pl)), "signature": digest(item)[:12]}
        if "datasource" in (pl.get("spec") or {}) or pl.get("kind", "").startswith("Prometheus"):
            var_sources.add(datasource(pl))
        used.update(refs(json.dumps(pl)))
    for path, title, pl, expr in fields(doc):
        dsname = datasource(pl)
        sources.add(dsname)
        tokens = refs(expr)
        used.update(tokens)
        row = {"panel": display(title), "plugin": display(pl.get("kind")), "source": display(dsname),
               "vars": sorted(map(display, tokens)), "signature": digest(expr)[:12],
               "metrics": [s for s in prom.METRICS if expr and s in str(expr)]}
        if not isinstance(expr, str) or not expr.strip():
            issues.append("Missing or unrecognized expression in " + display(title))
        elif local is not None:
            try:
                local.append({"dashboard": key, "field": ptr(path), "panel": display(title),
                              "query": prom.validate_query(expr)})
            except ValueError:
                issues.append("Sensitive or unsupported query omitted from local copy.")
        rows.append(row)
    if not rows:
        issues.append("No inline time series queries recognized. Inspect the installed schema.")
    undefined = used - set(mapping)
    if undefined:
        issues.append("Check undeclared variables or runtime macros " + ", ".join(sorted(map(display, undefined))))
    for src in sorted(sources | var_sources):
        choices = [d for d in ds if (d["default"] and d["kind"] in ("PrometheusDatasource", "PrometheusSource"))
                   ] if src == "(default)" else [d for d in ds if d["name"] == src]
        if len(choices) != 1:
            role = "variable" if src not in sources else ("panel and variable" if src in var_sources else "panel")
            issues.append("Cannot establish " + role + " datasource " + display(src) + " from namespaced resources.")
            continue
        d = choices[0]
        if d["namespace_param"] == "queryparam":
            if "namespace" not in mapping:
                issues.append("Scoped datasource with no namespace variable. Check the expanded project selection.")
            elif mapping["namespace"][1]["spec"].get("customAllValue") == ".*":
                issues.append("Scoped datasource with wildcard All. Check concrete namespace parameters.")
        elif d["restricted_hint"]:
            issues.append("Check project parameters at the restricted proxy for " + display(src))
    return {"name": key, "tab": tab(doc), "admin_variant": key.endswith("-admin"),
            "owners": sorted({display(x.get("kind")) for x in meta.get("ownerReferences", [])}),
            "conditions": conditions(doc), "variables": varinfo, "sources": sorted(map(display, sources)),
            "variable_sources": sorted(map(display, var_sources)),
            "panel_count": len(view.get("panels") or {}), "queries": rows, "review": issues}


def scan_logs(cluster, ns):
    """Optional bounded scan. Emit only category counts and component names."""
    try:
        apps = cluster.get("deployments.apps", ns)
    except Stop:
        return {"status": "inventory unavailable"}
    counts = {}
    for item in apps:
        key = name(item["metadata"]["name"])
        if not re.search(r"(^|-)perses(-|$)|prometheus-restricted|prom-label-proxy", key):
            continue
        if len(counts) >= 6:
            break
        try:
            logs = oc(*cluster.args, "logs", "-n", name(ns), "deployment/" + key, "--all-containers=true",
                      "--since=15m", "--tail=250", "--limit-bytes=262144")
        except Stop:
            counts[key] = {"status": "logs unavailable"}
            continue
        categories = {}
        for line in logs.splitlines():
            match = re.search(r"\b(400|401|403|422|429|500|502|503|504)\b", line)
            if not match and not re.search(r"bad_data|bad request|parse error|missing namespace|invalid parameter", line, re.I):
                continue
            kind = prom.classify(int(match.group(1)) if match else 0, "", line)
            categories[kind] = categories.get(kind, 0) + 1
        counts[key] = categories
    return counts or {"status": "no matching components"}


def check(args, cluster):
    notes = []
    ns = args.namespace
    info = {}
    try:
        init = cluster.get(DSCI)
        if len(init) == 1:
            mon = init[0].get("spec", {}).get("monitoring") or {}
            detected = mon.get("namespace")
            info = {"namespace": detected, "management": display(mon.get("managementState", "unset")),
                    "conditions": conditions(init[0])}
            ns = ns or detected
            if detected and ns != detected:
                notes.append("Explicit namespace differs from DSCI monitoring namespace.")
    except Stop as exc:
        notes.append("DSCI unavailable. " + str(exc))
    if not ns:
        notes.append("Using conventional monitoring namespace. Confirm with --namespace.")
        ns = "redhat-ods-monitoring"
    print("Monitoring namespace", name(ns), "  DSCI", json.dumps(info))
    try:
        ds = [describe_ds(d) for d in cluster.get(DATA, ns)]
    except Stop as exc:
        notes.append("PersesDatasource inspection incomplete. " + str(exc))
        ds = []
    docs = cluster.get(DASH, ns)
    local = [] if args.queries else None
    tabs = [describe(doc, ds, local) for doc in docs if tab(doc)]
    if not any(x["tab"] == "utilization" for x in tabs):
        notes.append("No recognized LLM Utilization dashboard. Check namespace, API, dashboard origin and version.")
    for item in ds:
        print("Datasource", item["name"], item["kind"], "namespace parameter", item["namespace_param"],
              "restricted hint", item["restricted_hint"], "default", item["default"])
    for board in tabs:
        print("\n", board["name"], " panels", board["panel_count"], " queries", len(board["queries"]),
              " owners", board["owners"], " conditions", board["conditions"])
        print("  variables", ", ".join(f"{k}@{v['source']}#{v['signature']}" for k, v in board["variables"].items()))
        for row in board["queries"]:
            print(" ", row["panel"], "|", row["source"], "|", ",".join(row["vars"]), "|", " ".join(row["metrics"]))
        for issue in board["review"]:
            print("  REVIEW", issue)
    comparisons = []
    for u in (b for b in tabs if b["tab"] == "utilization"):
        for p in (b for b in tabs if b["tab"] != "utilization"):
            common = u["variables"].keys() & p["variables"].keys()
            compare = {"utilization": u["name"], "peer": p["name"],
                       "same_variant": u["admin_variant"] == p["admin_variant"],
                       "common_sources": sorted(set(u["sources"]) & set(p["sources"])),
                       "different_common_variables": sorted(v for v in common if u["variables"][v] != p["variables"][v])}
            comparisons.append(compare)
            print("COMPARE", json.dumps(compare))
    if not comparisons:
        notes.append("No peer comparison available. Verify the dashboard inventory.")
    for note in notes:
        print("REVIEW", note)
    counts = scan_logs(cluster, ns) if args.logs else {}
    if counts:
        print("Uncorrelated component log counts (15 min)", json.dumps(counts))
    if args.out:
        dest = Path(args.out)
        dest.mkdir(mode=0o700, exist_ok=False)
        save(dest / "report.json", {"monitoring_namespace": ns, "dsci": info, "datasources": ds,
                                    "dashboards": tabs, "comparisons": comparisons, "notes": notes, "logs": counts})
        if local is not None:
            save(dest / "queries.local.json", local)
    print("\nInventory only. Compare actual browser responses for GPU, queue and a peer tab.")
    return 2 if notes or any(b["review"] for b in tabs) else 0

def snapshot(doc):
    m = doc["metadata"]
    key = name(m["name"])
    require(doc.get("kind") == "PersesDashboard" and doc.get("apiVersion", "").startswith("perses.dev/")
            and tab(doc) == "utilization" and key.startswith("dashboard-") and not m.get("deletionTimestamp"),
            "Choose the exact live dashboard- prefixed LLM Utilization PersesDashboard name.")
    view, base = body(doc)
    permitted = {}
    for path, title, pl, expr in fields(doc):
        if pl.get("kind") == "PrometheusTimeSeriesQuery" and isinstance(expr, str):
            try:
                prom.validate_query(expr)
            except ValueError:
                raise Stop("Empty or unsupported query. Repair the trusted source configuration instead.") from None
            permitted[ptr(path)] = expr
    require(permitted, "No supported PrometheusTimeSeriesQuery strings. Check the live schema.")
    for var, (i, item) in variables(view).items():
        if var not in ("namespace", "project", "model", "model_name", "modelName") or item.get("kind") != "ListVariable":
            continue
        spec = item["spec"]
        for field in VARIABLE_FIELDS:
            if field in spec:
                value = spec[field]
                validate_field(field, value)
                permitted[ptr(base + ("variables", i, "spec", field))] = value
    return {"format": 1, "name": key, "namespace": name(m["namespace"]), "uid": m["uid"],
            "apiVersion": doc["apiVersion"], "expectedSpecHash": digest(doc["spec"]), "fields": permitted}


def validate_field(field, value):
    if field == "query":
        prom.validate_query(value)
    elif field in ("allowMultiple", "allowAllValue"):
        require(type(value) is bool, "Use boolean variable flags.")
    elif field in ("defaultValue", "customAllValue"):
        values = value if isinstance(value, list) else [value]
        require(len(values) <= 100 and all(isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9._:/*$-]{0,180}", x)
                                          for x in values), "Unsupported variable value. Inspect manually.")
    else:
        raise Stop("Unsupported field.")


def replace_existing(doc, path, value):
    keys = [s.replace("~1", "/").replace("~0", "~") for s in path.split("/")[1:]]
    node = doc
    for key in keys[:-1]:
        node = node[int(key)] if isinstance(node, list) else node[key]
    require(keys[-1] in node, "Target field disappeared.")
    node[keys[-1]] = value


def plan(doc, candidate):
    current = snapshot(doc)
    require(set(candidate) == set(current) and all(candidate[k] == v for k, v in current.items() if k != "fields"),
            "Target, UID, API version or spec changed. Inspect again and export a fresh candidate.")
    require(isinstance(candidate["fields"], dict) and set(candidate["fields"]) == set(current["fields"]),
            "Do not add, remove or rename candidate fields.")
    prospective = copy.deepcopy(doc)
    ops = [{"op": "test", "path": "/metadata/" + attr, "value": doc["metadata"][attr]}
           for attr in ("uid", "resourceVersion")]
    for path, old in sorted(current["fields"].items()):
        value = candidate["fields"][path]
        try:
            validate_field(path.split("/")[-1], value)
        except ValueError:
            raise Stop("Invalid query. Supply plain, nonempty PromQL without credentials or URLs.") from None
        if value == old:
            continue
        replace_existing(prospective, path, value)
        ops.extend([{"op": "test", "path": path, "value": old}, {"op": "replace", "path": path, "value": value}])
    require(len(ops) > 2, "No changes requested.")
    current["expectedSpecHash"] = digest(prospective["spec"])
    return ops, current, prospective["spec"]


def change(args, cluster):
    ns, key = name(args.namespace), name(args.dashboard)
    if args.action == "export":
        save(args.file, snapshot(cluster.get(DASH, ns, key)))
        print("Saved private editable candidate. Compare against the matching release and a working query.")
        return 0
    cluster.pin(args.server)
    doc = cluster.get(DASH, ns, key)
    candidate = readfile(args.file)
    ops, undo, expected = plan(doc, candidate)
    token = digest([args.server, candidate])[:16]
    print("Review all edits locally. These affect every viewer of", ns + "/" + key)
    for op in ops:
        if op["op"] == "replace":
            print(" replace", display(op["path"]), "new hash", digest(op["value"])[:12])
    if doc["metadata"].get("ownerReferences"):
        print("Owner references found. Check reconciliation and change the supported source when managed.")
    if args.apply:
        require(args.confirm == token and args.backup, "Use the preview code and a new backup filename.")
    trial = cluster.patch(ns, key, ops, True)
    require(trial.get("spec") == expected, "Dry-run result differed. No changes applied.")
    if not args.apply:
        print("Server dry run passed. No change saved. Reviewed plan code", token)
        return 0
    save(args.backup, undo)
    updated = cluster.patch(ns, key, ops, False)
    require(updated.get("spec") == expected, "Write returned unexpected fields. Inspect the live object and backup.")
    observed = cluster.get(DASH, ns, key)
    require(snapshot(observed)["expectedSpecHash"] == undo["expectedSpecHash"] and
            observed["metadata"]["uid"] == undo["uid"], "Live spec changed after write. Check reconciliation.")
    print("Write verified on the API. Recheck after reconciliation and refresh all browser panels.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    subs = parser.add_subparsers(dest="action", required=True)
    inventory = subs.add_parser("check", allow_abbrev=False, help="Read all LLM dashboard variants")
    inventory.add_argument("--namespace", help="Override the DSCI monitoring namespace")
    inventory.add_argument("--logs", action="store_true", help="Count recent errors in monitoring component logs")
    inventory.add_argument("--out", help="New private output directory")
    inventory.add_argument("--queries", action="store_true", help="Also save local PromQL templates with --out")
    for verb in ("export", "repair", "rollback"):
        sub = subs.add_parser(verb, allow_abbrev=False)
        sub.add_argument("--namespace", required=True)
        sub.add_argument("--dashboard", required=True)
        sub.add_argument("--file", required=True, help="Local candidate or undo JSON")
        if verb != "export":
            sub.add_argument("--server", required=True, help="Expected HTTPS OpenShift API URL")
            sub.add_argument("--apply", action="store_true", help="Persist reviewed change after server dry run")
            sub.add_argument("--confirm", help="Plan code from preview")
            sub.add_argument("--backup", help="New private undo file required for --apply")
    args = parser.parse_args(argv)
    previous = os.umask(0o077)
    try:
        if args.action == "check":
            require(not args.queries or args.out, "--queries requires --out.")
            return check(args, Cluster())
        return change(args, Cluster())
    except Stop as exc:
        print("Stopped.", exc, file=sys.stderr)
    except FileExistsError:
        print("Stopped. Choose a new output path. Nothing overwritten locally.", file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print("Stopped. Check local files, permissions, JSON and the installed API schema. "
              "Raw data withheld. For interrupted writes re-read the live object.", file=sys.stderr)
    finally:
        os.umask(previous)
    return 1


if __name__ == "__main__":
    sys.exit(main())
