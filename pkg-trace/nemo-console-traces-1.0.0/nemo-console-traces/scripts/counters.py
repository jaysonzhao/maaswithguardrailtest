#!/usr/bin/env python3
"""Summarize an existing loopback-only port forward to the dedicated Collector's :8888."""
import argparse
import http.client
import math
import re
import sys
import time

PATTERN = re.compile(r'^otelcol_(receiver_accepted_spans|receiver_refused_spans|exporter_sent_spans|exporter_send_failed_spans)(?:_total)?(?:\{.*\})?\s+([0-9.+Ee-]+)(?:\s+\d+)?$')


def counters(text):
    result = {}
    for line in text.splitlines():
        hit = PATTERN.fullmatch(line)
        if not hit:
            continue
        key, raw = hit.groups()
        value = float(raw)
        if not math.isfinite(value) or value < 0:
            raise ValueError()
        result[key] = result.get(key, 0) + value
    return result


def read(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        conn.request("GET", "/metrics")
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError()
        body = reply.read(4194305)
        if len(body) > 4194304:
            raise ValueError()
        return counters(body.decode("utf-8"))
    finally:
        conn.close()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--port", type=int, default=18888)
    cli.add_argument("--watch", type=int, default=0, help="Seconds to monitor while testing in another terminal")
    a = cli.parse_args(argv)
    if not 1 <= a.port <= 65535 or not 0 <= a.watch <= 3600:
        cli.error("Use a valid port and 0 to 3600 seconds.")
    try:
        baseline = read(a.port)
        print("Initial", baseline or "No span counters yet. Verify the metrics endpoint and send a test.", flush=True)
        if not a.watch:
            return 0 if baseline else 2
        end = time.monotonic() + a.watch
        delta = {}
        while time.monotonic() < end:
            time.sleep(min(5, max(0, end - time.monotonic())))
            now = read(a.port)
            if any(k not in now or now[k] < n for k, n in baseline.items()):
                print("Counters reset. Check collector restarts and repeat.")
                return 2
            latest = {k: n - baseline.get(k, 0) for k, n in now.items()}
            if delta != latest:
                print("Change since start", latest, flush=True)
            delta = latest
        if delta.get("receiver_refused_spans") or delta.get("exporter_send_failed_spans"):
            print("Refusal or export error recorded. Check collector health, TLS and tenant permissions.")
            return 2
        if delta.get("receiver_accepted_spans") and delta.get("exporter_sent_spans"):
            print("Both counters increased. Confirm the service, span content and time window in Observe → Traces.")
            return 0
        print("No confirmed receive and export pair. Check the guide. Counter availability depends on the collector.")
        return 2
    except (OSError, ValueError, http.client.HTTPException, KeyboardInterrupt):
        print("Could not read local collector metrics. Verify the port forward, metrics binding and permissions.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
