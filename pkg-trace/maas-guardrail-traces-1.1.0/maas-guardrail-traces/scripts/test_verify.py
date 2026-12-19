"""Offline tests for bounded Tempo reads and matching both sides of a synthetic probe."""
import copy
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import verify as v
import cluster
from test_correlation import T, PARENT, ROW, TRACE, rail, blob, INJECTION

TWO = "c3" * 16


def pair():
    return [copy.deepcopy(ROW), dict(ROW, plan="premium", trace_id=TWO, parent_id="44" * 8,
                                    start_ns=T + 4_000_000_000, end_ns=T + 5_000_000_000)]


class Verify(unittest.TestCase):
    def test_private_end_to_end_pair(self):
        rows = pair()
        time = T + 4_020_000_000
        def other(name):
            return rail(name, traceId=TWO, parentSpanId="44" * 8, startTimeUnixNano=str(time),
                        endTimeUnixNano=str(time + 400))
        docs = [blob(rail()), blob(other("pii"), other(INJECTION))]
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "run.json"
            p.write_text(json.dumps(dict(version=1, rows=rows)))
            files = []
            for n, doc in enumerate(docs):
                f = Path(tmp) / ("trace%d.json" % n)
                f.write_text(json.dumps(doc))
                files.append(str(f))
            result = io.StringIO()
            with redirect_stdout(result), patch("verify.Cluster") as c:
                self.assertEqual(v.main(["--run", str(p), "--files", *files]), 0)
                self.assertIn("parent_linked=2", result.getvalue())
                self.assertNotIn("NEVER-PRINT-THIS", result.getvalue())
                c.assert_not_called()
                self.assertEqual(v.main(["--run", str(p), "--files", files[0]]), 2)

    def test_window_only_is_inconclusive(self):
        result = io.StringIO()
        with redirect_stdout(result):
            self.assertEqual(v.analyse([ROW], [blob(rail(traceId=TWO))]), 2)
        self.assertIn("time_only_checks=pii", result.getvalue())

    def test_gather_path_scope_and_untrusted_ids(self):
        paths = []
        def get(path, allow_missing=False):
            self.assertTrue(path.startswith("/proxy/nemo-observe/nemo/nemo-guardrails/api/"))
            paths.append(path)
            if "/search?" in path:
                q = parse_qs(urlsplit(path).query)
                self.assertIn('resource.service.name = "oss-nemo"', q["q"][0])
                self.assertIn('span.nemo.phase = "input"', q["q"][0])
                return {"traces": [{"traceID": TWO}, {"traceID": "../../token"}, {"traceID": TRACE}]}
            self.assertTrue(allow_missing)
            return None
        with redirect_stdout(io.StringIO()):
            self.assertEqual(v.gather(pair(), get), [])
        self.assertEqual(paths[2:], [v.PATH + "/traces/" + x for x in [TRACE, TWO]])

    def test_invalid_input_and_ranges(self):
        for field, val in [("plan", "secret"), ("trace_id", "../admin"), ("trace_id", "0" * 32),
                           ("case", "email"), ("start_ns", T + 9_000_000_000), ("http", True),
                           ("authorization", "x")]:
            rows = pair()
            rows[0][field] = val
            with self.assertRaises(v.Stop):
                v.validate({"version": 1, "rows": rows})
        with self.assertRaises(v.Stop):
            v.validate({"version": 1, "rows": []})
        with self.assertRaises(v.Stop):
            v.live("https://example.invalid", [dict(ROW, start_ns=5, end_ns=100)])

    def test_rejected_search_still_reads_ids(self):
        get = Mock(side_effect=[v.SearchUnavailable("unsupported"), blob(rail()), None])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(len(v.gather(pair(), get)), 1)
        self.assertTrue(get.call_args_list[-1].args[0].endswith(TWO))
        self.assertTrue(get.call_args_list[-2].args[0].endswith(TRACE))

    def test_service_identity(self):
        svc = {"spec": {"selector": {"app": "x"}, "ports": [{"name": "https", "port": 9443}]}}
        self.assertEqual(v.svc_port(svc), 9443)
        svc["spec"]["type"] = "ExternalName"
        with self.assertRaises(v.Stop):
            v.svc_port(svc)

    @patch("verify.LoopbackTLS")
    def test_tls_first_and_no_redirect(self, ls):
        conn, c = ls.return_value, Mock()
        conn.connect.side_effect = ssl.SSLError("certificate")
        r = v.Reader(c, None, 12345)
        with self.assertRaises(ssl.SSLError):
            r.get(v.PATH + "/search?q=1")
        c.run.assert_not_called()
        conn.connect.side_effect = None
        c.run.return_value = "private-key-example"
        conn.getresponse.return_value.status = 302
        with self.assertRaises(v.Stop) as exc:
            r.get(v.PATH + "/search?q=1")
        self.assertNotIn("private-key-example", str(exc.exception))
        self.assertEqual(conn.request.call_count, 1)
        with self.assertRaises(v.Stop):
            r.get("https://example.invalid/")
        conn.getresponse.return_value.status = 403
        with self.assertRaisesRegex(v.Stop, "denied"):
            r.get(v.PATH + "/search?q=1")

    @patch("verify.subprocess.Popen")
    def test_forward_cleanup(self, launch):
        proc = launch.return_value
        readfd, writefd = os.pipe()
        proc.stdout = os.fdopen(readfd, "rb")
        os.write(writefd, b"Forwarding from 127.0.0.1:44444 -> 9443\n")
        os.close(writefd)
        proc.poll.return_value = None
        with self.assertRaises(v.Stop):
            with v.forward(Mock(cmd=["oc"]), 9443) as port:
                self.assertEqual(port, 44444)
                raise v.Stop("interrupted")
        proc.terminate.assert_called_once()
        self.assertTrue(proc.stdout.closed)

    @patch("cluster.quiet")
    def test_wrong_server_or_insecure(self, run):
        for output in (["lab", "true"], ["lab", "", "https://wrong.example"]):
            run.side_effect = output
            with self.assertRaises(cluster.Stop):
                cluster.Cluster("https://api.example")


if __name__ == "__main__":
    unittest.main()
