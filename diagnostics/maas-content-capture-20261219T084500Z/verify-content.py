#!/usr/bin/env python3
"""Verify native content capture in Tempo without printing stored values.

Reports attribute and event names, field types, lengths and short digests so
that presence is proven while the captured text stays out of the report.
"""
import hashlib
import http.client
import json
import socket
import ssl
import sys
import urllib.parse

HOST = "distributed-tracing.openshift-cluster-observability-operator.svc"
NS, NAME, TENANT = "nemo-observe", "nemo", "nemo-guardrails"
PORT = 19460
TEXT_KEYS = ("guardrails.request.input", "guardrails.rail.input")
EVENT_TEXT = ("user_message", "message", "content", "guardrails.user_message", "text", "body", "user_message.content")


class T(http.client.HTTPSConnection):
    def connect(self):
        sock = socket.create_connection(("127.0.0.1", PORT), timeout=60)
        self.sock = self._context.wrap_socket(sock, server_hostname=HOST)


def get(path, token):
    ctx = ssl.create_default_context(cafile="/tmp/coo-service-ca.crt")
    c = T("127.0.0.1", PORT, context=ctx, timeout=60)
    c.request("GET", path, headers={"Authorization": "Bearer " + token, "Host": HOST, "Accept": "application/json"})
    r = c.getresponse()
    body = r.read().decode("utf-8", "replace")
    c.close()
    return r.status, body


def val(v):
    if not isinstance(v, dict):
        return None
    for k in ("stringValue", "intValue", "doubleValue", "boolValue", "arrayValue", "kvlistValue"):
        if k in v:
            return v[k]
    return None


def digest(x):
    s = json.dumps(x, sort_keys=True) if not isinstance(x, str) else x
    return hashlib.sha256(s.encode()).hexdigest()[:10]


def main():
    token = sys.stdin.read().strip()
    start, end = sys.argv[1], sys.argv[2]
    q = urllib.parse.quote('{ resource.service.name = "oss-nemo" }')
    st, body = get("/proxy/%s/%s/%s/api/search?q=%s&start=%s&end=%s&limit=20" % (NS, NAME, TENANT, q, start, end), token)
    traces = json.loads(body).get("traces") or []
    print("search http=%s traces=%d" % (st, len(traces)))
    for t in traces:
        tid = t.get("traceID")
        st, body = get("/proxy/%s/%s/%s/api/traces/%s" % (NS, NAME, TENANT, tid), token)
        d = json.loads(body)
        batches = d.get("batches") or []
        if not batches:
            for rs in d.get("resourceSpans", []) or []:
                batches.append({"resource": {"attributes": rs.get("resource", {}).get("attributes", [])},
                                "scopeSpans": rs.get("scopeSpans", [])})
        print("trace", tid, "http=%s" % st)
        for b in batches:
            for ss in b.get("scopeSpans") or []:
                for sp in ss.get("spans") or []:
                    attrs = {a.get("key"): val(a.get("value", {})) for a in sp.get("attributes") or []}
                    interesting = {k: v for k, v in attrs.items() if k in TEXT_KEYS}
                    other = sorted(k for k in attrs if k not in TEXT_KEYS)
                    line = "  span %-22s attrs=%s" % (sp.get("name"), other)
                    for k, v in sorted(interesting.items()):
                        line += " | %s type=%s len=%s sha=%s" % (
                            k, type(v).__name__, len(v) if isinstance(v, str) else "-", digest(v))
                    print(line)
                    for ev in sp.get("events") or []:
                        ea = {a.get("key"): val(a.get("value", {})) for a in ev.get("attributes") or []}
                        text = {k: v for k, v in ea.items() if k in EVENT_TEXT}
                        print("      event %-22s keys=%s%s" % (
                            ev.get("name"), sorted(ea),
                            "".join(" | %s type=%s len=%s sha=%s" % (k, type(v).__name__,
                                                                  len(v) if isinstance(v, str) else "-", digest(v))
                                    for k, v in sorted(text.items()))))


if __name__ == "__main__":
    main()
