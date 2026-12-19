#!/usr/bin/env python3
"""Compare a private probe ledger with fresh OpenShift console plugin or local trace evidence."""
import argparse
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import re
import selectors
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import urlencode

from cluster import Cluster, Stop, need
from correlation import analyse

NS = "openshift-cluster-observability-operator"
SERVICE = "distributed-tracing"
DNS = SERVICE + "." + NS + ".svc"
TEMPO_NS, NAME, TENANT = "nemo-observe", "nemo", "nemo-guardrails"
PATH = f"/proxy/{TEMPO_NS}/{NAME}/{TENANT}/api"
MAX_BODY = 4 * 1024 * 1024
TRACE = re.compile("[0-9a-f]{32}")
SIGNALS = {"chat completion", "email placeholder observed", "synthetic email visible", "injection block signal",
           "output block signal", "unconfirmed response", "request interrupted"}


def load_file(path, limit):
    p = Path(path)
    need(p.is_file() and p.stat().st_size <= limit, "Expected a bounded local JSON file.")
    with p.open("rb") as fh:
        raw = fh.read(limit + 1)
    need(len(raw) <= limit, "Local JSON too large.")
    data = json.loads(raw)
    need(isinstance(data, dict), "Expected a JSON object, never a HAR.")
    return data


def validate(doc):
    need(set(doc) == {"version", "rows"} and doc["version"] == 1, "Expected probe ledger version 1.")
    rows = doc["rows"]
    need(isinstance(rows, list) and 1 <= len(rows) <= 6, "No sent requests or invalid ledger length.")
    seen = set()
    last = 0
    for row in rows:
        need(set(row) - {"prompt_sha256"} == {"plan", "case", "trace_id", "parent_id", "start_ns", "end_ns", "http", "signal"},
             "Unexpected fields in ledger.")
        need(row["plan"] in ("free", "premium") and row["case"] in ("safe", "pii", "injection")
             and row["signal"] in SIGNALS and type(row["http"]) is int and
             (100 <= row["http"] <= 599 or row["http"] == 0), "Unknown case or outcome.")
        if "prompt_sha256" in row:
            need(isinstance(row["prompt_sha256"], str) and re.fullmatch("[0-9a-f]{64}", row["prompt_sha256"]),
                 "Invalid synthetic case digest.")
        tid, pid = row["trace_id"], row["parent_id"]
        need(TRACE.fullmatch(tid) and int(tid, 16) and re.fullmatch("[0-9a-f]{16}", pid) and
             int(pid, 16) and tid not in seen, "Invalid or repeated W3C identifier.")
        seen.add(tid)
        first, end = row["start_ns"], row["end_ns"]
        need(type(first) is int and type(end) is int and last <= first <= end and first > 0 and
             end - first <= 300_000_000_000, "Inconsistent probe timestamps.")
        last = end
    need(last - rows[0]["start_ns"] < 1800_000_000_000, "Use one run under 30 minutes.")
    return rows


def svc_port(service):
    spec = service["spec"]
    need(spec.get("type", "ClusterIP") == "ClusterIP" and spec.get("selector") and not spec.get("externalName"),
         "Expected the internal console plugin service.")
    tcp = [p for p in spec["ports"] if p.get("protocol", "TCP") == "TCP"]
    https = [p for p in tcp if "https" in p.get("name", "") and "metric" not in p.get("name", "")]
    chosen = https or tcp
    need(len(chosen) == 1 and 1 <= chosen[0]["port"] <= 65535, "Check the console plugin HTTPS service port.")
    return chosen[0]["port"]


@contextmanager
def forward(cluster, port, namespace=NS, service=SERVICE):
    cmd = cluster.cmd + ["-n", namespace, "port-forward", "--address", "127.0.0.1", "service/" + service, ":" + str(port)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 25
            local = None
            while time.monotonic() < deadline and proc.poll() is None:
                if not sel.select(0.25):
                    continue
                line = proc.stdout.readline(512)
                if not line:
                    break
                found = re.match(rb"Forwarding from 127\.0\.0\.1:(\d+) ->", line)
                if found:
                    local = int(found.group(1))
                    break
            need(local, "Cannot forward to the selected service. Check pods/portforward permission and service.")
            yield local
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()


class LoopbackTLS(http.client.HTTPSConnection):
    def connect(self):
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=DNS)
        except BaseException:
            raw.close()
            raise


class SearchUnavailable(Stop):
    pass


class Reader:
    def __init__(self, cluster, ctx, port):
        self.cluster, self.ctx, self.port = cluster, ctx, port
        self.token = None
        self.budget = 32 * 1024 * 1024

    def get(self, path, allow_missing=False):
        need(path.startswith(PATH + "/"), "Unexpected trace endpoint.")
        conn = LoopbackTLS(DNS, port=self.port, context=self.ctx, timeout=20)
        try:
            conn.connect()  # Authenticate the plugin before obtaining the local oc token.
            if not self.token:
                self.token = self.cluster.run("whoami", "-t")
                need(re.fullmatch("[!-~]{1,16384}", self.token), "No usable current oc bearer token.")
            conn.request("GET", path, headers={"Authorization": "Bearer " + self.token, "Host": DNS,
                                               "Accept": "application/json", "Accept-Encoding": "identity"})
            reply = conn.getresponse()
            if allow_missing and reply.status == 404:
                return None
            if reply.status in (401, 403):
                raise Stop("Trace read denied. Check login, plugin access and Tempo tenant permission.")
            if reply.status in (400, 404, 405, 422, 501) and path.startswith(PATH + "/search?"):
                raise SearchUnavailable("Search unsupported")
            need(reply.status == 200, f"Tracing plugin HTTP {reply.status}. Confirm route, instance and tenant.")
            data = reply.read(MAX_BODY + 1)
            self.budget -= len(data)
            need(len(data) <= MAX_BODY and self.budget >= 0, "Trace data over limit. Use a single test case.")
            need("json" in (reply.getheader("Content-Type") or "").lower(), "Plugin did not return JSON.")
            doc = json.loads(data)
            need(isinstance(doc, dict) and not doc.get("error"), "Invalid plugin response.")
            return doc
        finally:
            conn.close()


def gather(rows, get):
    """Use trace ID lookups even when the TraceQL index isn't caught up."""
    start = rows[0]["start_ns"] // 1_000_000_000 - 2
    end = rows[-1]["end_ns"] // 1_000_000_000 + 3
    ids = [r["trace_id"] for r in rows]
    for chk in ("pii", "prompt-injection"):
        query = '{ resource.service.name = "oss-nemo" && span.nemo.check = "' + chk + '" && span.nemo.phase = "input" }'
        params = urlencode(dict(q=query, start=start, end=end, limit=12))
        try:
            result = get(PATH + "/search?" + params)
            if "traces" not in result and "metrics" not in result:
                raise SearchUnavailable("Unknown response")
        except SearchUnavailable:
            print("REVIEW  TraceQL search unavailable. Checking recorded client IDs only.")
            break
        matches = result.get("traces") or []
        need(isinstance(matches, list), "Unexpected Tempo search format.")
        print("Indexed", chk, "trace hits", len(matches), "(capped)" if len(matches) >= 12 else "")
        for match in matches[:12]:
            tid = (match.get("traceID") or match.get("traceId") or "").lower()
            if TRACE.fullmatch(tid) and tid not in ids:
                ids.append(tid)
    found = []
    for tid in ids:
        trace = get(PATH + "/traces/" + tid, allow_missing=True)
        if trace is not None:
            found.append(trace)
    print("Retrieved trace details", len(found), "of", len(ids), "lookups including client IDs.")
    return found


def live(server, rows):
    now = time.time_ns()
    need(now - 3600_000_000_000 <= rows[0]["start_ns"] <= rows[-1]["end_ns"] <= now + 5_000_000_000,
         "Live check accepts runs from the past hour. Check the local clock.")
    c = Cluster(server)
    service = c.get("services", NS, SERVICE)
    port = svc_port(service)
    ca = c.get("configmaps", NS, "openshift-service-ca.crt")["data"]["service-ca.crt"]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=ca)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    with forward(c, port) as local:
        return gather(rows, Reader(c, ctx, local).get)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--run", required=True, help="Private JSON ledger from probe.py")
    p.add_argument("--content", choices=("client", "nemo", "both"),
                   help="Require prompt evidence in the selected spans in addition to the original rail checks")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--server", help="Trusted cluster API URL, live read as the current oc user")
    mode.add_argument("--files", nargs="+", help="Local Tempo or Jaeger trace details JSON, offline")
    args = p.parse_args(argv)
    try:
        rows = validate(load_file(args.run, 32768))
        if args.files:
            need(len(args.files) <= 30 and sum(Path(f).stat().st_size for f in args.files) <= 32 * 1024 * 1024,
                 "Use up to 30 trace files under 32 MiB in total.")
            data = [load_file(f, MAX_BODY) for f in args.files]
        else:
            data = live(args.server, rows)
        code = analyse(rows, data)
        if args.content:
            from content_evidence import analyse_content
            code = max(code, analyse_content(rows, data, args.content))
            print("The overall result also requires correlated NeMo guardrail evidence.")
        print("Review parent_linked separately. Time-only matches never establish propagation.")
        print("Only recorded requests were evaluated. A full comparison requires all six rows.")
        pairs = [(r["case"], r["plan"]) for r in rows]
        if any((case, p) not in pairs for case, _ in pairs for p in ("free", "premium")) or len(set(pairs)) != len(rows):
            print("REVIEW  Incomplete or duplicate subscription pair.")
            return 2
        return code
    except Stop as exc:
        print("Stopped.", exc, file=sys.stderr)
    except ssl.SSLError:
        print("Stopped. Verify the plugin serving certificate and cluster service CA.", file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print("Stopped. Check inputs, oc access and plugin version. Raw details withheld.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
