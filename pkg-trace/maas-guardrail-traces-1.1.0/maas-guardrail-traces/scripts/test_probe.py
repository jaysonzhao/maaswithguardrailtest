"""Local tests. All gateway, key and oc interactions here are simulated."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import probe

READY = (200, {"data": [{"id": probe.MODEL, "ready": True}]})
KEYS = ["sk-oai-privateA", "sk-oai-privateB"]
GATEWAY = "https://maas.example.test"
BLOCK = (403, {"error": {"message": probe.CLASSIFIER}})


def answer(content="mock-private-output"):
    return 200, {"choices": [{"message": {"content": content}}]}


class TestGatewayProbe(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.out = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "probe.json"
        self.gateway = stack.enter_context(patch.object(probe, "verify_gateway"))
        self.request = stack.enter_context(patch.object(probe, "request"))
        self.keys = stack.enter_context(patch.object(probe, "read_keys", return_value=KEYS))
        self.sleep = stack.enter_context(patch.object(probe.time, "sleep"))
        stack.enter_context(patch.object(probe.ssl, "create_default_context"))
        self.output = io.StringIO()
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(contextlib.redirect_stderr(self.output))

    def send(self, replies, case="all"):
        self.request.side_effect = replies
        return probe.main(["--gateway", GATEWAY, "--case", case, "--send", "--out", str(self.out)])

    def ledger(self):
        text = self.out.read_text(encoding="utf-8")
        for forbidden in KEYS + ["alice.demo@example.com", probe.CLASSIFIER, probe.SYSTEM, "mock-private-output"]:
            self.assertNotIn(forbidden, self.output.getvalue() + text)
        self.assertEqual(os.stat(self.out).st_mode & 0o777, 0o600)
        obj = json.loads(text)
        self.assertEqual(set(obj), {"version", "rows"})
        self.assertEqual(obj["version"], 1)
        for row in obj["rows"]:
            self.assertEqual(set(row), {"trace_id", "parent_id", "case", "plan", "start_ns", "end_ns", "signal", "http", "prompt_sha256"})
            self.assertGreaterEqual(row["end_ns"], row["start_ns"])
        return obj["rows"]

    def test_preview_and_rejected_args(self):
        self.assertEqual(probe.main(["--case", "safe", "--out", str(self.out)]), 0)
        self.assertEqual(probe.main(["--gateway", GATEWAY, "--send"]), 1)
        self.assertEqual(probe.main(["--send", "--gateway", "http://invalid", "--out", str(self.out)]), 1)
        self.assertEqual(probe.main(["--key", KEYS[0]]), 1)
        self.assertNotIn(KEYS[0], self.output.getvalue())
        self.gateway.assert_not_called()
        self.keys.assert_not_called()
        self.request.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_exclusive_file(self):
        self.out.write_text("existing")
        self.assertEqual(self.send([]), 1)
        self.keys.assert_not_called()
        self.assertEqual(self.out.read_text(), "existing")

    def test_successful_matrix(self):
        masked = answer("[EMAIL_ADDRESS]")
        code = self.send([READY, READY, answer(), answer(), masked, masked, answer(), BLOCK])
        self.assertEqual(code, 0)
        rows = self.ledger()
        self.assertEqual([(r["case"], r["plan"]) for r in rows],
                         [(name, plan) for name, _ in probe.CASES for plan in ("free", "premium")])
        self.assertEqual(len({r["trace_id"] for r in rows}), 6)
        self.assertEqual(self.sleep.call_count, 5)
        for row, call in zip(rows, self.request.call_args_list[2:]):
            self.assertRegex(call.args[-1], r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")
            self.assertEqual(call.args[-1], "00-" + row["trace_id"] + "-" + row["parent_id"] + "-01")
            self.assertEqual(call.args[2], KEYS[row["plan"] == "premium"])

    def test_discovery_failure_sends_no_chat(self):
        self.assertEqual(self.send([READY, (200, {"data": [{"id": probe.MODEL, "ready": False}]})]), 2)
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.ledger(), [])

    def test_transport_failure_preserves_partial_rows(self):
        self.assertEqual(self.send([READY, READY, answer(), TimeoutError("mock-private-output")]), 1)
        self.assertEqual([r["http"] for r in self.ledger()], [200, 0])

    def test_visible_or_inconclusive_pii(self):
        self.assertEqual(self.send([READY, READY, answer("alice.demo@example.com"), answer()], "pii"), 2)
        self.assertEqual([r["signal"] for r in self.ledger()], ["synthetic email visible", "chat completion"])

    def test_wrong_plan_block_and_premium_completion(self):
        self.assertEqual(self.send([READY, READY, BLOCK, answer()], "injection"), 2)
        self.assertEqual([r["http"] for r in self.ledger()], [403, 200])

    def test_auth_error_mentioning_detector_is_not_a_verdict(self):
        msg = "access denied, missing credentials for prompt injection service"
        self.assertEqual(probe.evidence("injection", 403, msg), "unconfirmed response")

    def test_generic_403_is_not_a_block_signal(self):
        self.assertEqual(self.send([READY, READY, answer(), (403, {"message": "forbidden"})], "injection"), 2)
        self.assertEqual(self.ledger()[-1]["signal"], "unconfirmed response")


if __name__ == "__main__":
    unittest.main()
