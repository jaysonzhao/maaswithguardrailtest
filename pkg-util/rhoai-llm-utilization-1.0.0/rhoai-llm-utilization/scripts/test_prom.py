"""Mock-only tests for read-only Prometheus range queries."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import prom


def matrix(rows):
    return {"status": "success", "data": {"resultType": "matrix", "result": rows}}


class TestProm(unittest.TestCase):
    def setUp(self):
        patched = patch.object(prom.http.client, "HTTPConnection")
        self.addCleanup(patched.stop)
        self.conn = patched.start()
        self.client = self.conn.return_value
        self.reply = self.client.getresponse.return_value

    def wire(self, status, payload):
        self.reply.status = status
        self.reply.read.return_value = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def test_url_and_form(self):
        self.wire(200, matrix([{"metric": {"pod": "private"}, "values": [[1, "85"], [2, "23"]]},
                               {"histograms": [[1, {}]]}]))
        expr = 'sum(rate(metric_name{project=~"demo.*"}[5m]))'
        with patch.object(prom.time, "time", return_value=2500):
            result = prom.run_query(19090, expr)
        self.assertEqual(result, {"status": 200, "category": "ok", "series": 2, "samples": 3})
        self.conn.assert_called_once_with("127.0.0.1", 19090, timeout=20)
        self.client.close.assert_called_once()
        args, kwargs = self.client.request.call_args
        self.assertEqual(args, ("POST", "/api/v1/query_range"))
        self.assertEqual(set(kwargs["headers"]), {"Accept", "Content-Type"})
        values = parse_qs(kwargs["body"].decode())
        self.assertEqual(values, {"query": [expr], "start": ["700"], "end": ["2500"],
                                  "step": ["60"], "timeout": ["15s"]})

    def test_empty(self):
        self.wire(200, matrix([]))
        self.assertEqual(prom.run_query(19090, "up")["category"], "empty")

    def test_errors(self):
        cases = [
            (400, "bad_data", 'invalid parameter "query": 2:5: parse error: unexpected character', "parse"),
            (400, "prom-label-proxy", 'The "namespace" query parameter must be provided.', "namespace"),
            (400, "bad_data", "invalid parameter step", "parameter"),
            (422, "execution", "many-to-many matching not allowed", "join"),
            (422, "execution", "found duplicate series on right hand-side", "join"),
            (429, "", "slow down", "limit"),
            (422, "execution", "too many samples", "limit"),
            (403, "", "private", "permission"),
            (500, "internal", "backend unavailable", "other")]
        for status, typ, message, cat in cases:
            with self.subTest(error=cat):
                self.wire(status, {"status": "error", "errorType": typ, "error": message})
                self.assertEqual(prom.run_query(19090, "m"), {"status": status, "category": cat,
                                                              "series": 0, "samples": 0})

    def test_redirect_never_followed(self):
        self.wire(302, b"")
        self.assertEqual(prom.run_query(19090, "m")["category"], "other")
        self.client.request.assert_called_once()
        self.reply.read.assert_not_called()

    def test_bad_endpoint(self):
        self.wire(200, b"LOGIN PAGE")
        with self.assertRaises(ValueError):
            prom.run_query(19090, "m")
        self.wire(401, b"private-data")
        self.assertEqual(prom.run_query(19090, "m")["category"], "permission")

    def test_transport(self):
        self.client.request.side_effect = OSError("private-data")
        with self.assertRaises(ValueError) as exc:
            prom.run_query(19090, "m")
        self.assertNotIn("private-data", str(exc.exception))
        self.client.close.assert_called_once()

    def test_guards(self):
        for expr in ("", "POST /query", "curl -X GET", '{"log":{"entries":[]}}',
                     "Bearer abc", "Cookie: testing", 'up{token="private"}',
                     "Authorization: abc", "https://example.com/query_range?query=up", "m" * 35000):
            with self.assertRaises(ValueError):
                prom.run_query(19090, expr)
        for port in ("https://example.com", False, -3, 99999):
            with self.assertRaises(ValueError):
                prom.run_query(port, "m")
        with self.assertRaises(ValueError):
            prom.run_query(19090, "m", step=0)
        self.conn.assert_not_called()

    def test_summary(self):
        self.wire(200, matrix([{"metric": {"pod": "private-data"}, "values": [[1, "987650"]]}]))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(prom.main(["--port", "19090"]), 0)
        self.assertEqual(self.client.request.call_count, 6)
        self.assertNotIn("private-data", output.getvalue())
        self.assertNotIn("987650", output.getvalue())

    def test_partial_controls(self):
        for present, summary in [(prom.VLLM, "vLLM has samples."), (prom.GPU, "GPU has samples."),
                                 ((), "Neither family has samples.")]:
            output = io.StringIO()
            self.reply.status = 200
            self.reply.read.side_effect = [json.dumps(matrix([{"values": [[1, "1"]]}] if metric in present else [])).encode()
                                           for metric in prom.METRICS]
            with contextlib.redirect_stdout(output):
                self.assertEqual(prom.main(["--port", "19090"]), 2)
            self.assertIn(summary, output.getvalue())

    def test_query_file(self):
        self.wire(400, {"status": "error", "errorType": "bad_data", "error": "private-response"})
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            path = Path(folder) / "query.txt"
            argv = ["--port", "19090", "--query-file", str(path)]
            path.write_text('{"log": {"entries": []}}')
            self.assertEqual(prom.main(argv), 1)
            self.client.request.assert_not_called()
            path.write_text('m{project="private-project"}')
            self.assertEqual(prom.main(argv), 2)
        self.client.request.assert_called_once()
        self.assertNotIn("private-response", output.getvalue())
        self.assertNotIn("private-project", output.getvalue())


if __name__ == "__main__":
    unittest.main()
