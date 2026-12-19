"""Synthetic content checks. No trace data is printed by these tests."""
import base64
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest

from content_evidence import analyse_content
from correlation import SKEW_NS
from probe import CASES, SYSTEM
from test_correlation import TRACE, PARENT, ROW, T, SECRET, attr, blob, rail

PROMPTS = dict(CASES)
OTHER = "32" * 16
REQUEST, RAIL = "guardrails.request.input", "guardrails.rail.input"
EVENT, ALIAS = "guardrails.user_message", "demo.nemo_input"
USER = [{"role": "user", "content": SECRET}]


def client(plan="free", case="safe", prompt=None, **kwargs):
    attrs = [attr("demo.plan", plan), attr("demo.case", case),
             attr("demo.prompt", PROMPTS[case] if prompt is None else prompt)]
    span = rail(spanId=PARENT, attributes=attrs)
    span.update(kwargs)
    return blob(span, service="maas-guardrail-demo")


def native(key=REQUEST, value=json.dumps(USER), **kwargs):
    return blob(rail(attributes=[attr(key, value), attr("nemo.phase", "input")], **kwargs))


class ContentEvidence(unittest.TestCase):
    def check(self, status, *blobs, mode="nemo", rows=(ROW,)):
        out = StringIO()
        with redirect_stdout(out):
            actual = analyse_content(rows, blobs, mode)
        text = out.getvalue()
        for secret in (SECRET, SYSTEM, *PROMPTS.values()):
            self.assertNotIn(secret, text)
        self.assertEqual(actual, status, text)
        return text

    def test_client_binding(self):
        for plan in ("free", "premium"):
            for case in PROMPTS:
                row = dict(ROW, plan=plan, case=case)
                self.check(0, client(plan, case), mode="client", rows=[row])
        for item in (client(plan="premium"), client(case="pii"), client(prompt=SECRET),
                     client(prompt=SYSTEM + PROMPTS["safe"]), client(prompt=""),
                     client(spanId="23" * 8), client(traceId=OTHER), native("demo.prompt", PROMPTS["safe"])):
            self.check(2, item, mode="client")

    def test_native_input(self):
        for key in (REQUEST, RAIL):
            for payload in (USER, {"messages": USER}):
                self.assertIn(key, self.check(0, native(key, json.dumps(payload))))
        self.check(2, native(ALIAS, SECRET))
        for value in ("", "null", "{}", "[]", SECRET, json.dumps([{"role": "system", "content": SYSTEM}]),
                      json.dumps([{"role": "user", "content": False}]), json.dumps({"messages": SECRET})):
            self.check(2, native(REQUEST, value))
        for value in (" ", "[]", "[REDACTED]", "<masked>", "null", "***", None, False):
            self.check(2, native(ALIAS, value))
            self.check(2, native(RAIL, json.dumps([{"role": "user", "content": value}])))
        self.check(2, native(SECRET, SECRET))
        self.check(2, blob(rail(attributes=[attr(ALIAS, SECRET)]), service=SECRET))

    def test_events(self):
        def event(name, key, value):
            return blob(rail(events=[dict(name=name, attributes=[attr(key, value)])]))
        for key in ("user_message", "content", "message", EVENT):
            self.assertIn(EVENT, self.check(0, event(EVENT, key, SECRET)))
        self.check(2, event(EVENT, SECRET, SECRET))
        self.check(2, event(SECRET, "message", SECRET))
        self.check(2, event(EVENT, "message", "[redacted]"))
        self.check(2, native(EVENT, SECRET))

    def test_clock_and_identity(self):
        text = self.check(2, client(), native(traceId=OTHER), native(traceId=OTHER), mode="both")
        self.assertIn("time_only_candidate_traces=1", text)
        self.assertIn("time_only_unproven=" + REQUEST, text)
        self.check(0, native(startTimeUnixNano=T-SKEW_NS, endTimeUnixNano=ROW["end_ns"]+SKEW_NS))
        for item in (native(startTimeUnixNano=T-SKEW_NS-1), native(endTimeUnixNano=ROW["end_ns"]+SKEW_NS+1),
                     native(endTimeUnixNano=T-1), native(spanId=None), native(traceId="0"*32)):
            self.check(2, item)

    def test_both_per_row(self):
        self.check(0, client(), native(), mode="both")
        self.check(2, client(), mode="both")
        self.check(2, native(), mode="both")
        self.check(2, client(), mode="nemo")
        self.check(2, native(), mode="client")
        rows = [ROW, dict(ROW, trace_id=OTHER, plan="premium", start_ns=T+2_000_000_000,
                          end_ns=T+3_000_000_000, parent_id="33"*8)]
        kwargs = dict(traceId=OTHER, startTimeUnixNano=rows[1]["start_ns"], endTimeUnixNano=rows[1]["end_ns"])
        pair = [client(), native(), client("premium", spanId=rows[1]["parent_id"], **kwargs)]
        self.assertEqual(2, self.check(2, *pair, rows=rows, mode="both").count("content=both"))
        self.check(0, *pair, native(**kwargs), rows=rows, mode="both")

    def test_needs_input_phase_for_rail_content(self):
        for other in ([], [attr("nemo.phase", "output")], [attr("nemo.phase", "unknown")]):
            self.check(2, blob(rail(attributes=[attr(RAIL, json.dumps(USER))] + other)))

    def test_formats(self):
        tid, sid = (base64.b64encode(bytes.fromhex(v)).decode() for v in (TRACE, PARENT))
        batch = client(traceId=tid, spanId=sid)["batches"][0]
        self.check(0, {"resourceSpans": [batch]}, mode="client")
        batch["instrumentationLibrarySpans"] = batch.pop("scopeSpans")
        self.check(0, {"trace": {"batches": [batch]}}, mode="client")
        fields = [dict(key="event", value=EVENT), dict(key="message", value=SECRET)]
        span = dict(spanID="42"*8, processID="p", startTime=T//1000, duration=3, logs=[dict(fields=fields)])
        trace = dict(traceID=TRACE, processes={"p": {"serviceName": "oss-nemo"}}, spans=[span])
        self.check(0, {"data": [trace]})

    def test_missing_conflicting_malformed(self):
        self.check(2)
        self.check(2, native(), rows=[])
        self.check(2, native(), mode=SECRET)
        self.check(2, native(), {"batches": [SECRET]})
        self.check(2, native(), native(value="[]"))
        self.check(0, native(), native())
        self.check(2, blob(rail(attributes=[attr(REQUEST, json.dumps(USER))] * 2)))


if __name__ == "__main__":
    unittest.main()
