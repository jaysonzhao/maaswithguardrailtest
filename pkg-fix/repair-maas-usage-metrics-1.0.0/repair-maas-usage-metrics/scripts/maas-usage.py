#!/usr/bin/env python3
"""Diagnose the OpenShift AI 3.6 Usage and My Usage dashboards or preview one repair."""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

DSCI = "dscinitializations.dscinitialization.opendatahub.io"
CFG = "configs.maas.opendatahub.io"
TEN = "maastenantconfigs.maas.opendatahub.io"
TNS = "models-as-a-service"
TNAME = "default-tenant"
CRD = "customresourcedefinitions.apiextensions.k8s.io"
PDS = "persesdatasources.perses.dev"
PDB = "persesdashboards.perses.dev"
LOKI = "lokistacks.loki.grafana.com"
OTEL = "opentelemetrycollectors.opentelemetry.io"
MON = "monitorings.services.platform.opendatahub.io"
SC = "storageclasses.storage.k8s.io"
STACK = "data-science-usage-logs-lokistack"
COL = "data-science-usage-logs-collector"
PROXY = "usage-logs-tenancy-proxy"
PAIRS = [("Usage", "usage-logs-all", "dashboard-4-maas-usage-logs-admin"),
         ("My Usage", "usage-logs-multi-tenancy", "dashboard-5-maas-usage-logs")]
NEEDED = {"access_key_id", "access_key_secret", "bucketnames", "endpoint", "region",
          "insecure", "s3ForcePathStyle"}
READINESS = ["MonitoringReady", "MonitoringStackAvailable", "PersesAvailable", "UsageLogsCollectorAvailable"]
NA = object()


class Stop(Exception):
    pass


def need(test, msg):
    if not test:
        raise Stop(msg)


def path(obj, dotted, default=None):
    for key in dotted.split("."):
        if not isinstance(obj, dict) or key not in obj:
            return default
        obj = obj[key]
    return obj


def name(obj):
    return path(obj, "metadata.name", "?")


def dns(value):
    return (isinstance(value, str) and 0 < len(value) <= 253 and
            all(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", part) for part in value.split(".")))


def cond(obj):
    return {x.get("type"): x.get("status") for x in (path(obj, "status.conditions") or [])}


def nsargs(ns):
    return ["-n", ns] if ns else []


def run(args, payload=None):
    try:
        c = subprocess.run(["oc"] + args, input=payload, capture_output=True, text=True,
                           timeout=50, check=False)
    except FileNotFoundError:
        raise Stop("Install oc and log in to OpenShift first.") from None
    except (OSError, subprocess.SubprocessError):
        raise Stop("oc failed or timed out. Recheck the cluster state before retrying.") from None
    if c.returncode:
        err = c.stderr.lower()
        for pattern, msg in [("forbidden", "RBAC denied"), ("unauthorized", "login required"),
                             ("doesn't have a resource type", "API not served"),
                             ("no matches for kind", "API not served"), ("certificate", "TLS error"),
                             ("conflict", "resource changed"), ("test failed", "resource changed"),
                             ("denied the request", "admission denied"), ("notfound", "resource not found")]:
            if pattern in err:
                raise Stop(msg)
        raise Stop("oc failed. Check login, RBAC, API availability, validation and admission locally.")
    return c.stdout.strip()


class Cluster:
    def __init__(self, expected=None):
        ctx = run(["config", "current-context"])
        need(ctx and "\n" not in ctx, "Select an oc context.")
        flags = ["--context=" + ctx]
        self.server = run(flags + ["whoami", "--show-server"])
        u = urlsplit(self.server)
        need(u.scheme == "https" and u.hostname and not u.username and not u.password and
             not u.query and not u.fragment and u.path in ("", "/") and
             re.fullmatch(r"https://[a-zA-Z0-9.\[\]:_-]+/?", self.server), "Check API server URL.")
        need(expected is None or expected == self.server, "Wrong API server. No changes attempted.")
        insecure = run(flags + ["config", "view", "--minify", "-o",
                                "jsonpath={.clusters[0].cluster.insecure-skip-tls-verify}"])
        need(insecure in ("", "false"), "Use a kubeconfig with a trusted CA and TLS verification enabled.")
        self.flags = flags + ["--server=" + self.server, "--insecure-skip-tls-verify=false", "--request-timeout=35s"]
        print("OpenShift API", self.server)

    def call(self, args, payload=None):
        return run(self.flags + args, payload)

    def get(self, kind, key=None, ns=None):
        args = ["get", kind] + ([key, "--ignore-not-found"] if key else []) + nsargs(ns)
        s = self.call(args + ["-o", "json"])
        if key:
            return json.loads(s) if s else None
        return json.loads(s)["items"]

    def secret(self, ns, key):
        need(dns(key), "Invalid Secret reference.")
        # Do not serialize values to Python, files, terminal output or command arguments.
        template = r'go-template={{range $k,$v := .data}}{{if $v}}{{$k}}{{"\n"}}{{end}}{{end}}'
        keys = self.call(["get", "secret", key, "-n", ns, "-o", template])
        return NEEDED.difference(keys.splitlines())


def get_dsci(c):
    items = c.get(DSCI)
    need(len(items) == 1 and not path(items[0], "metadata.deletionTimestamp"), "Expected one active DSCI.")
    d = items[0]
    mon = path(d, "spec.monitoring") or {}
    ns = mon.get("namespace") or "redhat-ods-monitoring"
    need(dns(ns) and "." not in ns, "Verify the DSCI monitoring namespace.")
    return d, mon, ns


def forwarding(m):
    return any(path(m, key) for key in ("usageLogs.exporters", "usageLogs.credentialSecret",
                                       "logs.storage", "logForwarding.storage"))


class Report:
    def __init__(self, c):
        self.c = c
        self.problems = 0
        self.gaps = 0

    def say(self, level, msg):
        self.problems += int(level == "CHECK")
        self.gaps += int(level == "UNKNOWN")
        print(f"{level:7} {msg}")

    def read(self, kind, key=None, ns=None, optional=False):
        try:
            return self.c.get(kind, key, ns)
        except Stop as exc:
            self.say("NOTE" if optional else "UNKNOWN", f"{kind} {key or ''} {ns or ''} - {exc}")
            return NA

    def signals(self, label, obj):
        found = {k: v for k, v in cond(obj).items() if k in READINESS}
        if found:
            self.say("CHECK" if set(found.values()) != {"True"} else "OK",
                     label + " " + " ".join(f"{k}={v}" for k, v in found.items()))
        return found

    def perses(self, ns):
        providers = self.read(PDS, ns=ns)
        dashboards = self.read(PDB, ns=ns)
        for title, key, board in PAIRS:
            if dashboards is not NA:
                by_name = [d for d in dashboards if name(d) == board]
                match = [d for d in (by_name or dashboards) if
                         ('"' + key + '"') in json.dumps(d.get("spec")) and not name(d).startswith("maas-portal-")]
                if not match:
                    self.say("CHECK", f"{title} dashboard reference to {key} not confirmed in {ns}. Check the installed manifest.")
                else:
                    self.say("INFO", f"{title} dashboard " + ", ".join(name(d) for d in match))
                    if title == "My Usage" and any('"usage-logs-all"' in json.dumps(d.get("spec")) for d in match):
                        self.say("CHECK", "My Usage also references the admin datasource. Stop user testing and review isolation.")
            if providers is NA:
                continue
            p = next((p for p in providers if name(p) == key), None)
            if not p:
                self.say("CHECK", f"{title} missing PersesDatasource {ns}/{key}. Follow section 2.")
                continue
            kind = path(p, "spec.config.plugin.kind") or path(p, "spec.config.spec.plugin.kind")
            bad = path(p, "metadata.deletionTimestamp") or any(
                v != "True" for k, v in cond(p).items() if k in ("Available", "Ready", "Reconciled", "Synced"))
            if bad or (kind and kind != "LokiDatasource"):
                self.say("CHECK", f"{key} has an unready condition, a deletion timestamp or an unexpected plugin. Review section 2.")
            elif not kind:
                self.say("UNKNOWN", f"{key} exists. Inspect the installed Perses plugin schema in section 2.")
            else:
                self.say("OK", f"{key} exists with LokiDatasource. Confirm dashboard visibility in section 2.")
        if providers is not NA and any(name(x) == "usage-logs-all" for x in providers):
            self.say("NOTE", "If the same message persists, check datasource discovery as the affected user before changing storage.")

    def readiness(self, ns, legacy, storage):
        stack_name = "usage" if legacy else STACK
        stacks = self.read(LOKI, ns=ns)
        if stacks is not NA:
            stack = next((s for s in stacks if name(s) == stack_name), None)
            if not stack:
                other = ", ".join(name(s) for s in stacks) or "none"
                self.say("CHECK", f"Expected LokiStack {stack_name} not found. Observed {other}. Review sections 3–4.")
            else:
                ready = cond(stack).get("Ready", "unknown")
                self.say("OK" if ready == "True" else "CHECK", f"LokiStack {stack_name} Ready={ready}")
        cols = self.read(OTEL, ns=ns)
        if cols is not NA:
            names = [name(x) for x in cols if "usage" in name(x)]
            self.say("INFO" if names else "CHECK", "Usage collector resources " + (", ".join(names) or "not identified"))
        svcs = self.read("services", ns=ns)
        slices = self.read("endpointslices.discovery.k8s.io", ns=ns)
        for service in [PROXY, "usage-logs-collector" if legacy else COL + "-headless"]:
            if svcs is NA:
                break
            if not any(name(x) == service for x in svcs):
                self.say("CHECK", f"Expected service {service} absent. Confirm live names and operator reconciliation.")
            elif slices is not NA:
                ready = sum(1 for sl in slices if sl["metadata"].get("labels", {}).get("kubernetes.io/service-name") == service
                            for ep in sl.get("endpoints", []) if path(ep, "conditions.ready") is True)
                self.say("OK" if ready else "CHECK", f"{service} ready endpoints={ready}")
        pvcs = self.read("persistentvolumeclaims", ns=ns, optional=True)
        if pvcs is not NA:
            for pvc in pvcs:
                if "usage" in name(pvc) and path(pvc, "status.phase") != "Bound":
                    self.say("CHECK", f"Unbound claim {name(pvc)}. Check PVC events and scheduling.")
        if storage.get("storageClassName"):
            sc = self.read(SC, storage["storageClassName"])
            if sc is None:
                self.say("CHECK", "Referenced storage class missing. Resolve storage before any changes.")

    def components(self):
        # Ask oc to return just rollout metadata, never deployment environments or log bodies.
        fmt = "custom-columns=NS:.metadata.namespace,N:.metadata.name,DESIRED:.spec.replicas,READY:.status.readyReplicas"
        try:
            text = self.c.call(["get", "deployments.apps", "-A", "--no-headers", "-o", fmt])
        except Stop as exc:
            self.say("NOTE", f"Optional controller inventory unavailable - {exc}. Check section 1 locally.")
            return
        found = False
        for line in text.splitlines():
            cols = line.split()
            if len(cols) != 4:
                continue
            ns, item, desired, ready = cols
            if not re.search(r"maas-controller|rhods-operator|opendatahub-operator|loki-operator|perses-operator|opentelemetry-operator|cluster-observability-operator", item):
                continue
            found |= "maas-controller" in item
            self.say("INFO" if desired == ready and desired.isdigit() and int(desired) else "CHECK",
                     f"Deployment {ns}/{item} ready={ready}/{desired}")
        if not found:
            self.say("NOTE", "No deployment matching maas-controller. Confirm the operator workload name in section 1.")

    def check(self, check_secret=False):
        d, m, ns = get_dsci(self.c)
        state = m.get("managementState", "unset")
        self.say("INFO", f"DSCI {name(d)}  monitoring namespace {ns}  managementState={state}")
        if state != "Managed":
            self.say("CHECK", "Confirm monitoring is operator-managed. Follow section 1.")
        self.components()
        observed = self.signals("DSCI", d)
        monitors = self.read(MON, optional=True)
        if monitors is not NA:
            for obj in monitors:
                observed.update(self.signals("Monitoring/" + name(obj), obj))
        if not observed:
            self.say("UNKNOWN", "Cannot confirm observability conditions. Check the installed Monitoring API.")
        elif set(READINESS) - observed.keys():
            self.say("NOTE", "Unreported conditions on this build " + ", ".join(sorted(set(READINESS) - observed.keys())))
        cfg = self.read(CFG, "default")
        legacy = path(cfg, "spec.usageLogging") is True
        if cfg is None:
            self.say("CHECK", "MaaS Config/default missing. Restore operator-managed MaaS first.")
        elif cfg is not NA:
            self.say("CHECK" if legacy else "OK", "Legacy usageLogging is true. Review disable-legacy in section 3."
                     if legacy else "Legacy usageLogging is off or omitted.")
        self.perses(ns)
        logs = m.get("usageLogs") or {}
        storage = logs.get("storage") or {}
        if not storage:
            if forwarding(m):
                self.say("CHECK", "Forwarding or shared storage detected. Confirm the intended data destination. No automatic conversion.")
            else:
                self.say("CHECK", "No DSCI usageLogs.storage. For local 3.6 showback review enable-storage in section 3.")
        else:
            self.say("INFO", f"DSCI usage storage configured. Mode={storage.get('credentialMode', 'static')}.")
            if check_secret and storage.get("credentialMode", "static") == "static" and storage.get("type") == "s3":
                try:
                    missing = self.c.secret(ns, storage.get("secretName"))
                    self.say("CHECK" if missing else "OK", "Missing or empty S3 fields " + ", ".join(sorted(missing))
                             if missing else "Static S3 fields present. Access and bucket health still require verification.")
                except Stop as exc:
                    self.say("UNKNOWN", f"Referenced S3 Secret - {exc}")
        if cfg is not NA and cfg is not None:
            self.readiness(ns, legacy, storage)
        else:
            self.say("NOTE", "Cannot select the correct stack or collector until Config/default is readable.")
        tenant = self.read(TEN, TNAME, TNS)
        if tenant is None:
            self.say("CHECK", f"Missing {TNS}/{TNAME}. Verify the default tenant before changing telemetry.")
        elif tenant is not NA:
            tel = path(tenant, "spec.telemetry") or {}
            enabled = tel.get("enabled", "default")
            org = path(tel, "logs.captureOrganization", "default")
            user = path(tel, "logs.captureUser", "default")
            phase = path(tenant, "status.phase", "unknown")
            self.say("CHECK" if enabled is False or phase in ("Error", "Failed", "Degraded") else "INFO",
                     f"{TNAME} phase={phase} telemetry={enabled} captureOrganization={org} captureUser={user}")
            if enabled is False:
                self.say("NOTE", "Review enable-telemetry in section 5 after fixing datasource discovery.")
        print(f"Review items={self.problems}  unknown={self.gaps}. Read-only. Section 6 verifies live dashboard data.")
        return 2 if self.problems else (3 if self.gaps else 0)


def required(c, kind, key, ns=None):
    obj = c.get(kind, key, ns)
    need(obj and not path(obj, "metadata.deletionTimestamp"), f"Missing or deleting {kind}/{key}.")
    return obj


def properties(c, kind, obj, dotted):
    crd = required(c, CRD, kind)
    v = obj["apiVersion"].split("/")[-1]
    versions = [x for x in crd["spec"]["versions"] if x["name"] == v and x.get("served")]
    need(len(versions) == 1, "Cannot confirm the live API version.")
    s = versions[0]["schema"]["openAPIV3Schema"]
    for part in dotted.split("."):
        s = s.get("properties", {}).get(part, {})
    need(s.get("properties"), f"Installed CRD does not confirm {dotted}. Check version and operator health.")
    return s["properties"]


def storage_target(c, d, m, ns, args):
    need(m.get("managementState") == "Managed", "Monitoring must be Managed first.")
    need(path(required(c, "namespaces", ns), "status.phase") == "Active", "Monitoring namespace is not Active.")
    usage = m.get("usageLogs") or {}
    need(usage.get("storage") is None, "Existing usage storage found. No replacement or resizing.")
    need(not forwarding(m),
         "Forwarding or shared storage detected. Review data destinations manually.")
    need(dns(args.secret) and dns(args.storage_class), "Provide --secret NAME and --storage-class NAME.")
    fields = properties(c, DSCI, d, "spec.monitoring.usageLogs")
    props = path(fields, "storage.properties", {})
    need({"type", "secretName"}.issubset(props) and "s3" in props["type"].get("enum", ["s3"]),
         "Live DSCI does not confirm S3 storage support.")
    storage = {"type": "s3", "secretName": args.secret}
    if "credentialMode" in props:
        need("static" in props["credentialMode"].get("enum", ["static"]), "Static credentials not supported.")
        storage["credentialMode"] = "static"
    need("storageClassName" in props, "Live API has no storageClassName. Confirm the version-specific PVC defaults before setup.")
    storage["storageClassName"] = args.storage_class
    if args.size:
        need(args.size in path(fields, "size.enum", []), "Size must match an advertised usageLogs.size value.")
        need(usage.get("size") in (None, args.size), "Refusing to replace the existing size.")
    for kind in (LOKI, OTEL, PDS, PDB):
        need(cond(required(c, CRD, kind)).get("Established") == "True", f"CRD {kind} not established.")
    need(c.get(LOKI, STACK, ns) is None, "Existing usage LokiStack found. Inspect ownership before adoption.")
    required(c, SC, args.storage_class)
    try:
        missing = c.secret(ns, args.secret)
    except Stop as exc:
        raise Stop(f"Cannot verify S3 Secret in {ns} - {exc}") from None
    need(not missing, "Missing or empty S3 Secret fields " + ", ".join(sorted(missing)))
    print("This activates persistent usage logging and can allocate compute, PVCs and object storage.")
    print("The Secret shape was checked. No S3 connection or retention check was made.")
    updates = {"spec.monitoring.usageLogs.storage": storage}
    if args.size and not usage.get("size"):
        updates["spec.monitoring.usageLogs.size"] = args.size
    return updates


def plan(c, args):
    d, m, ns = get_dsci(c)
    cfg = required(c, CFG, "default")
    old = path(cfg, "spec.usageLogging")
    need(old is None or isinstance(old, bool), "Unexpected Config usageLogging value.")
    if args.action == "disable-legacy":
        need(old is True, "Legacy usageLogging is already off or absent. No change needed.")
        need("usageLogging" in properties(c, CFG, cfg, "spec"), "Legacy field not supported.")
        print("Migration can interrupt usage collection and remove legacy collector resources. Confirm a migration window.")
        return CFG, cfg, None, {"spec.usageLogging": False}
    need(old is not True, "Review the legacy migration first. See section 3.")
    if args.action == "enable-storage":
        return DSCI, d, None, storage_target(c, d, m, ns, args)
    tenant = required(c, TEN, TNAME, TNS)
    need(m.get("managementState") == "Managed" and path(m, "usageLogs.storage.secretName"),
         "Configure local usage storage first or follow the forwarding-only procedure.")
    need(cond(required(c, LOKI, STACK, ns)).get("Ready") == "True", "Repair Loki readiness first.")
    fields = properties(c, TEN, tenant, "spec.telemetry")
    need("enabled" in fields, "Telemetry field not supported.")
    upd = {}
    if path(tenant, "spec.telemetry.enabled") is not True:
        upd["spec.telemetry.enabled"] = True
    for flag, field in [(args.capture_organization, "captureOrganization"), (args.capture_user, "captureUser")]:
        key = "spec.telemetry.logs." + field
        if flag and path(tenant, key) is not True:
            need(field in path(fields, "logs.properties", {}), f"The installed API does not support {field}.")
            upd[key] = True
    need(upd, "Requested telemetry is already set. No change needed.")
    if args.capture_user or path(tenant, "spec.telemetry.logs.captureUser") is True:
        print("Privacy review required. Individual user attribution will be active.")
    print("Confirm consent for the resulting tenant telemetry. Existing log settings are preserved unless selected.")
    return TEN, tenant, TNS, upd


def make_patch(obj, updates):
    # Add missing parent maps once. Avoid replacing siblings or carrying whole specs in receipts.
    meta = obj["metadata"]
    ops = [{"op": "test", "path": "/metadata/" + k, "value": meta[k]} for k in ("uid", "resourceVersion")]
    made = set()
    for dotted, value in updates.items():
        parts = dotted.split(".")
        for i in range(1, len(parts)):
            part = ".".join(parts[:i])
            if part in made:
                continue
            cur = path(obj, part)
            need(isinstance(cur, dict) or cur is None, f"Unexpected non-object at {part}.")
            if cur is None:
                ops.append({"op": "add", "path": "/" + "/".join(parts[:i]), "value": {}})
                made.add(part)
        ops.append({"op": "add", "path": "/" + "/".join(parts), "value": value})
    return ops


def check_result(result, obj, updates):
    need(path(result, "metadata.uid") == path(obj, "metadata.uid"), "Target identity changed.")
    for dotted, val in updates.items():
        actual = path(result, dotted)
        if isinstance(val, dict):
            need(isinstance(actual, dict) and all(actual.get(k) == v for k, v in val.items()),
                 "Requested fields changed or pruned by admission. Recheck before proceeding.")
        else:
            need(actual == val, "Requested value changed or pruned by admission. Recheck before proceeding.")


def change(c, args):
    kind, obj, ns, updates = plan(c, args)
    key = name(obj)
    need(dns(key), "Invalid resource name.")
    need(c.call(["auth", "can-i", "patch", kind + "/" + key] + nsargs(ns)) == "yes",
         "Cannot confirm patch permission.")
    ops = make_patch(obj, updates)
    cmd = ["patch", kind, key] + nsargs(ns) + ["--type=json", "--patch-file=/dev/stdin", "-o", "json"]
    print("Target", kind, ns or "(cluster)", key)
    before = {}
    for dotted, value in updates.items():
        prev = path(obj, dotted, NA)
        need(prev is NA or prev is None or isinstance(prev, bool), "Unexpected existing field. Review the resource.")
        before[dotted] = {"present": prev is not NA, "value": None if prev is NA else prev}
        print(" ", dotted, "<absent>" if prev is NA else json.dumps(prev), "->", json.dumps(value, sort_keys=True))
    payload = json.dumps(ops)
    check_result(json.loads(c.call(cmd + ["--dry-run=server"], payload)), obj, updates)
    if not args.apply:
        print("Server dry run passed. No changes saved. To apply the reviewed action, add --apply --server", c.server)
        return 0
    note = {"server": c.server, "resource": kind, "namespace": ns, "name": key, "uid": obj["metadata"]["uid"],
            "previousResourceVersion": obj["metadata"]["resourceVersion"], "before": before, "requested": updates,
            "note": "Pre-change receipt only. Check live state. Do not blindly reverse storage or migration."}
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    receipt = "maas-usage-" + args.action + "-" + stamp + ".json"
    with os.fdopen(os.open(receipt, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        json.dump(note, f, indent=2)
    print("Private pre-change receipt", receipt)
    result = json.loads(c.call(cmd, payload))
    check_result(result, obj, updates)
    print("API accepted the patch. Wait for reconciliation and rerun check. Verify in the dashboard.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", nargs="?", default="check",
                        choices=["check", "disable-legacy", "enable-storage", "enable-telemetry"])
    parser.add_argument("--server", help="Expected HTTPS API server, required for all writes")
    parser.add_argument("--apply", action="store_true", help="Persist one reviewed change after a server dry run")
    parser.add_argument("--check-secret", action="store_true", help="Check referenced static S3 key names during check")
    parser.add_argument("--secret", help="Existing static S3 Secret name for enable-storage")
    parser.add_argument("--storage-class", help="Existing storage class name for enable-storage")
    parser.add_argument("--size", help="Optional size advertised by the installed DSCI for a new store")
    parser.add_argument("--capture-organization", action="store_true", help="Opt in to organization attribution")
    parser.add_argument("--capture-user", action="store_true", help="Opt in to personal attribution with approval")
    args = parser.parse_args(argv)
    try:
        need(not args.apply or (args.action != "check" and args.server), "Writes require a repair action and --server URL.")
        need(not args.check_secret or args.action == "check", "--check-secret is for check only.")
        need(args.action == "enable-storage" or all(x is None for x in (args.secret, args.storage_class, args.size)),
             "Storage options are for enable-storage only.")
        need(args.action == "enable-telemetry" or not (args.capture_organization or args.capture_user),
             "Capture options are for enable-telemetry only.")
        c = Cluster(args.server)
        if args.action == "check":
            return Report(c).check(args.check_secret)
        return change(c, args)
    except Stop as exc:
        print("Stopped.", exc, file=sys.stderr)
    except (KeyboardInterrupt, Exception):
        print("Stopped. Unexpected API shape, local error or interruption. Raw output suppressed.", file=sys.stderr)
    if args.apply:
        print("Verify live state before retrying. A write may have reached the API.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
