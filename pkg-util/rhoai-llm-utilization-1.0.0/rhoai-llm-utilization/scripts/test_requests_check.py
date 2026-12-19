"""Offline tests with synthetic, non-sensitive panel evidence."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests_check as check


def row(**overrides):
    return dict({"panel": "private control", "query": 'up{project="private-project"}',
                 "status": 200, "endpoint": "query_range", "namespace": "private-scope",
                 "start": 0, "end": "120", "step": "1m"}, **overrides)


class TestRequests(unittest.TestCase):
    def run_case(self, data, code):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(output), patch("socket.socket") as sock:
            filename = Path(folder) / "private-file.json"
            filename.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
            self.assertEqual(check.main([str(filename)]), code, output.getvalue())
            sock.assert_not_called()
        self.assertNotIn("private", output.getvalue())
        return output.getvalue()

    def test_compare_families(self):
        rows = [row(status=400, panel="GPU utilization", error='invalid parameter "query": parse error: private'),
                row(status=400, panel="Running / waiting", errorType="bad_data",
                    namespace="private-2", step="30s"), row()]
        output = self.run_case(rows, 2)
        for term in ("Row 1 [GPU]", "Row 2 [running/waiting]", "Both families show HTTP 400",
                     "Peer row 3", "namespace, step", "parse", "parameter", "HTTP 200 controls=1"):
            self.assertIn(term, output)

    def test_error_categories(self):
        for status, error, category in [(401, "", "permission"), (403, "", "permission"),
                                        (422, "many-to-many matching not allowed", "join"),
                                        (400, "namespace query parameter required", "namespace"),
                                        (400, "invalid parameter step", "parameter"),
                                        (200, "permission denied", "permission"),
                                        (429, "", "limit"), (500, "private", "other")]:
            with self.subTest(status=status):
                output = self.run_case([row(status=status, error=error)], 2)
                self.assertIn(f"({category})", output)
                self.assertIn("Capture a working peer", output)

    def test_range(self):
        for step in ("1m30s", "500ms", 10, "60.5", 0.5):
            self.run_case([row(step=step, start="2025-11-12T10:00:00.12345Z",
                               end="2025-11-12T11:05:00+01:00")], 0)
        for step in (0, -1, "1.5m", "1s2m", "0ms", "1e3000", "NaN", "5mins", ""):
            with self.subTest(step=step):
                self.assertIn("invalid step", self.run_case([row(step=step)], 2))
        self.assertIn("end precedes start", self.run_case([row(start=200)], 2))
        self.assertIn("invalid start", self.run_case([row(start="2026-02-30T00:00:00Z")], 2))
        self.assertIn("invalid end", self.run_case([row(end="now")], 2))

    def test_omissions_and_variables(self):
        item = {"panel": "private", "status": 200, "endpoint": "query_range"}
        output = self.run_case([item], 2)
        for key in ("missing query", "start", "end", "step"):
            self.assertIn(key, output)
        self.run_case([dict(item, endpoint="query", query='up{pod=~"x.*$"}')], 0)
        self.assertIn("empty namespace", self.run_case([row(namespace="")], 2))
        for item in [row(step="$__interval"), row(namespace="$project"), row(query='up{n="${private}"}'),
                     row(query='up{project="[[project]]"}')]:
            self.assertIn("unexpanded", self.run_case([item], 2))

    def test_peer_selection(self):
        rows = [row(status=400), row(panel="private-2", endpoint="query"), row(),
                row(panel="private-3", step="60", start="1970-01-01T00:00:00Z")]
        self.assertIn("Peer row 4 shows recorded parameters match", self.run_case(rows, 2))

    def test_reject_unsanitized_or_invalid(self):
        cases = [{"log": {"entries": []}}, [], [1], [row(headers=[])], [row(query={"query": "private"})],
                 [row(status=True)], [row(status="400")], [row(status=999)], [row(panel="")],
                 [row(step=False)], [row(step=float("nan"))], [row(endpoint="private")],
                 [row(query='up{token="private"}')], [row(panel="Cookie: private")],
                 [row(errorType="Authorization: private")], [row(namespace="Bearer private")],
                 [row(error="https://private.invalid")], [row(error='{"log":{"entries":[]}}')],
                 [row(query="x" * 33000)], b'{"private":', b'\xff', b" " * (check.MAX_BYTES + 1),
                 b'[{"panel":"private","panel":"B","status":200,"endpoint":"query","query":"up"}]']
        for i, item in enumerate(cases):
            with self.subTest(case=i):
                self.assertIn("Rejected input", self.run_case(item, 1))


if __name__ == "__main__":
    unittest.main()
