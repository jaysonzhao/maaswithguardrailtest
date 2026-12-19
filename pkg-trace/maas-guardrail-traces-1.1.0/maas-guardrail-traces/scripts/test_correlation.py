"""Synthetic evidence only. Run python3 -B -m unittest discover -s scripts."""
import base64
from contextlib import redirect_stdout
from io import StringIO
import unittest

from correlation import analyse, PII, INJECTION

T = 1_750_000_000_000_000_000
TRACE, PARENT = "a1" * 16, "b2" * 8
ROW = dict(trace_id=TRACE, parent_id=PARENT, plan="free", case="safe",
           start_ns=T, end_ns=T + 500_000_000, http=200, signal="chat completion")
SECRET = "NEVER-PRINT-THIS"


def attr(key, value):
    return dict(key=key, value={"boolValue" if isinstance(value, bool) else "stringValue": value})


def rail(check=PII, stopped=False, phase="input", **kwargs):
    attrs = [attr("nemo.check", check), attr("nemo.phase", phase),
             attr("nemo.stopped", stopped), attr("prompt", SECRET)]
    s = dict(traceId=TRACE, parentSpanId=PARENT, spanId=("11" if check == PII else "22") * 8,
             startTimeUnixNano=str(T), endTimeUnixNano=str(T + 1000), attributes=attrs, name=SECRET)
    s.update(kwargs)
    return s


def blob(*spans, service="oss-nemo"):
    return {"batches": [{"resource": {"attributes": [attr("service.name", service)]},
                         "scopeSpans": [{"spans": spans}]}]}


class Correlation(unittest.TestCase):
    def check(self, status, *blobs, row=ROW):
        out = StringIO()
        with redirect_stdout(out):
            actual = analyse([row], blobs)
        self.assertNotIn(SECRET, out.getvalue())
        self.assertEqual(actual, status, out.getvalue())
        return out.getvalue()

    def test_plans(self):
        for plan in ("free", "premium"):
            for case in ("safe", "pii", "injection"):
                row = dict(ROW, plan=plan, case=case)
                if case == "pii":
                    row["signal"] = "email placeholder observed"
                spans = [rail()]
                if plan == "premium":
                    if case == "injection":
                        row.update(http=403, signal="injection block signal")
                    spans.append(rail(INJECTION, case == "injection"))
                self.check(0, blob(*spans), row=row)
                self.check(2, blob(*spans), row=dict(row, signal="unconfirmed response"))
                self.check(2, blob(*spans), row=dict(row, http=429))

    def test_block_needs_both_signals(self):
        row = dict(ROW, plan="premium", case="injection", http=403, signal="injection block signal")
        self.check(0, blob(rail(INJECTION, True)), row=row)
        for value in ("true", 1, False):
            self.check(2, blob(rail(INJECTION, value)), row=row)
        self.check(2, blob(rail(stopped=True), rail(INJECTION)), row=row)
        self.check(2, blob(rail(INJECTION, True)), row=dict(row, http=200, signal="output block signal"))

    def test_status_error_is_not_a_successful_check(self):
        self.check(2, blob(rail(status={"code": "STATUS_CODE_ERROR", "message": SECRET})))
        row = dict(ROW, plan="premium", case="injection", http=403, signal="injection block signal")
        self.check(0, blob(rail(INJECTION, True, status={"code": 2})), row=row)
        self.check(2, blob(rail(INJECTION, True), rail(status={"code": 2})), row=row)

    def test_string_stop_is_not_a_pass(self):
        self.check(2, blob(rail(stopped="true")))

    def test_reject_wrong_rails(self):
        self.check(2, blob(rail(), rail(INJECTION)))
        self.check(2, blob(rail()), row=dict(ROW, plan="premium"))
        self.check(2, blob(rail(stopped=True)))
        self.check(2, blob(rail(phase="output")))
        self.check(2, blob(rail(), service=SECRET))
        self.check(2, blob(rail(SECRET)))
        self.check(2, blob(rail()), row=dict(ROW, case="pii", signal="synthetic email visible"))

    def test_noise_time_only_stale(self):
        probe = rail(attributes=[], name="/health", traceId="11" * 16)
        self.check(2, blob(probe))
        self.check(0, blob(probe, rail()))
        msg = self.check(2, blob(rail(traceId="42" * 16), probe))
        self.assertIn("time_only_candidate_traces=1", msg)
        for s in (rail(endTimeUnixNano=T - 1), rail(startTimeUnixNano=None),
                  rail(startTimeUnixNano=T - 4_000_000_000), rail(endTimeUnixNano=T + 5_000_000_000)):
            self.assertIn("stale_or_invalid=1", self.check(2, blob(s)))

    def test_chain_across_services(self):
        mid = "44" * 8
        child = blob(rail(parentSpanId=mid))
        parent = blob(rail(spanId=mid, attributes=[]), service="intermediary")
        self.assertIn("parent_linked=0", self.check(0, child))
        msg = self.check(0, child, child, parent)
        self.assertIn("same_trace_inputs=1 parent_linked=1", msg)
        self.check(2, child, blob(rail(spanId=mid, parentSpanId="11" * 8, attributes=[])))

    def test_otlp_old_and_new(self):
        tid = base64.b64encode(bytes.fromhex(TRACE)).decode()
        batch = blob(rail(traceId=tid))["batches"][0]
        self.check(0, {"resourceSpans": [batch]})
        batch["instrumentationLibrarySpans"] = batch.pop("scopeSpans")
        self.check(0, {"trace": {"batches": [batch]}})

    def test_jaeger(self):
        s = dict(processID="p", spanID="22" * 8, startTime=T // 1000, duration=500,
                 tags=[dict(key="nemo.phase", value="input"), dict(key="nemo.check", value=PII)],
                 references=[dict(refType="CHILD_OF", spanID=PARENT)])
        data = dict(traceID=TRACE, processes={"p": {"serviceName": "oss-nemo"}}, spans=[s])
        self.assertIn("parent_linked=1", self.check(0, {"data": [data]}))

        del s["duration"]
        self.check(2, {"data": [data]})

    def test_by_request(self):
        other = "34" * 16
        rows = [ROW, dict(ROW, trace_id=other, plan="premium")]
        spans = [rail(), rail(INJECTION, traceId=other)]
        with redirect_stdout(StringIO()):
            self.assertEqual(2, analyse(rows, [blob(*spans)]))
            self.assertEqual(0, analyse(rows, [blob(*spans, rail(traceId=other))]))

    def test_malformed_or_conflicting(self):
        self.check(2, {"batches": [SECRET]})
        self.check(2, blob(rail(), rail(stopped=True)))
        self.check(2, blob(rail(traceId=SECRET)))
        self.check(2, blob(rail(attributes=[attr("nemo.check", PII)] * 2)))
        self.check(2)
        self.assertEqual(2, analyse([], []))


if __name__ == "__main__":
    unittest.main()
