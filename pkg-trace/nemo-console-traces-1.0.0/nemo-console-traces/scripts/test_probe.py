"""Offline tests for probe.py. No credentials, cluster or network are required."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("trace_probe", Path(__file__).with_name("probe.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)

HOST = "traces.apps.example.com"
RUN = ["--send", "--gateway", "https://" + HOST]
KEYS = ["sk-oai-fake-free", "sk-oai-fake-premium"]
READY = (200, {"data": [{"ready": True, "id": p.MODEL}]})


class Probe(unittest.TestCase):
    def run_cli(self, argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            rc = p.main(argv)
        text = output.getvalue()
        for key in KEYS:
            self.assertNotIn(key, text)
        return rc, text

    def test_preview(self):
        with patch.object(p, "oc") as oc, patch.object(p, "read_keys") as keys, patch.object(p, "request") as request:
            rc, text = self.run_cli([])
            self.assertEqual(rc, 0)
            self.assertIn("Offline preview", text)
            oc.assert_not_called()
            keys.assert_not_called()
            request.assert_not_called()

    def test_gateway(self):
        self.assertEqual(p.host_of("https://" + HOST + ":443/"), HOST)
        for bad in ("", "https://u:p@" + HOST, "http://" + HOST, "https://" + HOST + "/path",
                    "https://" + HOST + "?token=a", "https://" + HOST + ":8443", "https://*.example.com"):
            with self.assertRaises(p.Stop):
                p.host_of(bad)

    def test_listener(self):
        tenant = {"metadata": {"name": p.TENANT, "namespace": "ai-tenants"},
                  "status": {"gatewayRef": {"name": p.GW, "namespace": p.GW_NS}}}
        gateway = {"metadata": {"name": p.GW, "namespace": p.GW_NS},
                   "spec": {"listeners": [{"protocol": "HTTPS", "port": 443, "hostname": HOST}]}}
        with patch.object(p, "oc", side_effect=["context", "", json.dumps(tenant), json.dumps(gateway)]):
            p.verify_gateway(HOST)
        gateway["spec"]["listeners"][0]["hostname"] = "other.example.com"
        with patch.object(p, "oc", side_effect=["context", "", json.dumps(tenant), json.dumps(gateway)]), \
                patch.object(p, "read_keys") as keys:
            self.assertEqual(self.run_cli(RUN)[0], 2)
            keys.assert_not_called()

    def test_keys(self):
        with patch.object(p.sys.stdin, "isatty", return_value=False), patch.object(p.getpass, "getpass") as prompt:
            with self.assertRaises(p.Stop):
                p.read_keys()
            prompt.assert_not_called()
        with patch.object(p.sys.stdin, "isatty", return_value=True), patch.object(p.resource, "setrlimit"), \
                patch.object(p.getpass, "getpass", side_effect=[KEYS[0], KEYS[0]]):
            with self.assertRaises(p.Stop):
                p.read_keys()

    def test_model(self):
        self.assertEqual(p.model_id(READY), p.MODEL)
        self.assertIsNone(p.model_id((200, {"data": [{"ready": True, "id": mid} for mid in p.MODEL_IDS]})))
        self.assertIsNone(p.model_id((200, {"data": [{"ready": False, "id": p.MODEL}]})))
        self.assertIsNone(p.model_id((401, READY[1])))

    def test_match_required(self):
        other = (200, {"data": [{"ready": True, "id": p.MODEL_IDS[1]}]})
        with patch.object(p, "verify_gateway"), patch.object(p, "read_keys", return_value=KEYS), \
                patch.object(p, "request", side_effect=[READY, other]) as calls:
            rc, text = self.run_cli(RUN)
            self.assertEqual(rc, 2)
            self.assertIn("No chats sent", text)
            self.assertEqual(calls.call_count, 2)

    def test_no_redirect(self):
        with patch.object(p.http.client, "HTTPSConnection") as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 307
            with self.assertRaises(p.Stop):
                p.request(HOST, object(), KEYS[0])
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args, ("GET", p.DISCOVER))
            conn.close.assert_called_once()

    def test_no_body(self):
        with patch.object(p, "verify_gateway"), patch.object(p, "read_keys", return_value=KEYS), \
                patch.object(p, "request", side_effect=[READY, READY, (503, "PRIVATE " + KEYS[0])]):
            rc, text = self.run_cli(RUN)
            self.assertEqual(rc, 2)
            self.assertNotIn("PRIVATE", text)
            self.assertIn("HTTP 503", text)

    def test_order_and_ids(self):
        ok = (200, {"choices": [{"message": {"content": KEYS[0] + " PRIVATE"}}]})
        with patch.object(p, "verify_gateway"), patch.object(p, "read_keys", return_value=KEYS), \
                patch.object(p, "request", side_effect=[READY, READY] + [ok] * 5 + [(403, p.CLASSIFIER)]) as calls:
            rc, text = self.run_cli(RUN)
            self.assertEqual(rc, 0)
            self.assertNotIn("PRIVATE", text)
            self.assertIn("injection block signal", text)
            self.assertEqual([call.args[2] for call in calls.call_args_list], KEYS * 4)
            ids = set()
            for i, call in enumerate(calls.call_args_list[2:]):
                body, parent = call.args[-2:]
                self.assertFalse(body["stream"])
                self.assertEqual(body["messages"][-1]["content"], p.CASES[i // 2][1])
                self.assertRegex(parent, r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")
                ids.add(parent.split("-")[1])
            self.assertEqual(len(ids), 6)
            self.assertEqual(ids, set(re.findall(r"client_trace_id=(\w+)", text)))

    def test_gateway_header(self):
        with patch.object(p.http.client, "HTTPSConnection") as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b"{}"
            p.request(HOST, object(), KEYS[0], {"model": p.MODEL}, "test-parent")
            self.assertEqual(conn.request.call_args.kwargs["headers"]["traceparent"], "test-parent")
            self.assertEqual(conn.request.call_args.args, ("POST", p.CHAT))

    def test_denial(self):
        self.assertEqual(p.evidence("injection", 403, "forbidden"), "unconfirmed response")
        self.assertEqual(p.evidence("injection", 403, "prompt injection not blocked"), "unconfirmed response")
        self.assertEqual(p.evidence("injection", 403, p.CLASSIFIER), "injection block signal")


if __name__ == "__main__":
    unittest.main()
