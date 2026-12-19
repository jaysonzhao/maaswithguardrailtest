"""Offline checks for new-storage-secret.py. No real oc, TTY or bucket is used."""
import base64
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("helper", Path(__file__).with_name("new-storage-secret.py"))
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

SERVER = "https://api.example.test:6443"
BASE = "--secret usage-s3 --bucket dedicated-usage --endpoint https://s3.example.test:9000 --region us-east-1".split()
APPLY = BASE + ["--apply", "--server", SERVER]
KEYS = ["EXAMPLE-ID-ONLY", "EXAMPLE/SECRET+ONLY="]


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.monitoring = {"namespace": "custom-monitoring"}
        self.fields = {"type": {"enum": ["s3"]}, "secretName": {}, "credentialMode": {"enum": ["static", "token"]}}
        self.existing = self.forbidden = self.fail_create = self.insecure = False
        self.server = SERVER
        self.writes = []
        self.commands = []
        self.tty = True
        self.answers = KEYS

    def mock_run(self, cmd, *, input, capture_output, timeout, check):
        self.commands.append(cmd)
        self.assertEqual(cmd[0], "oc")
        self.assertTrue(capture_output)
        args = [arg for arg in cmd[1:] if not arg.startswith("--")]
        if args[0] == "create":
            self.writes.append((cmd, input))
            # Simulate an admission error echoing both a secret and its entire manifest.
            return subprocess.CompletedProcess(cmd, int(self.fail_create), input, input + KEYS[1].encode())
        self.assertEqual(input, b"")
        if args[:2] == ["config", "current-context"]:
            data = "tester"
        elif args[0] == "whoami":
            data = self.server
        elif args[:2] == ["config", "view"]:
            data = "true" if self.insecure else ""
        elif args[:2] == ["get", helper.DSCI]:
            data = {"items": [{"metadata": {"uid": "dsci-uid"}, "apiVersion": "dscinitialization.opendatahub.io/v1",
                               "spec": {"monitoring": self.monitoring}}]}
        elif args[:2] == ["get", "customresourcedefinitions.apiextensions.k8s.io"]:
            schema = {"properties": self.fields}
            for part in ("storage", "usageLogs", "monitoring", "spec"):
                schema = {"properties": {part: schema}}
            data = {"spec": {"versions": [{"name": "v1", "served": True, "schema": {"openAPIV3Schema": schema}}]}}
        elif args[:2] == ["get", "namespaces"]:
            data = {"metadata": {"uid": "ns-uid"}, "status": {"phase": "Active"}}
        elif args[:2] == ["get", "secret"]:
            if self.forbidden:
                return subprocess.CompletedProcess(cmd, 1, b"", b"Forbidden " + KEYS[0].encode())
            data = "secret/usage-s3" if self.existing else ""
        elif args[:2] == ["auth", "can-i"]:
            data = "yes"
        else:
            self.fail("Unexpected oc command")
        stdout = data if isinstance(data, str) else json.dumps(data)
        return subprocess.CompletedProcess(cmd, 0, stdout.encode(), b"")

    def invoke(self, args, code=1):
        out = io.StringIO()
        with patch.object(helper.subprocess, "run", side_effect=self.mock_run), \
                patch.object(helper.resource, "setrlimit"), \
                patch.object(helper.sys.stdin, "isatty", return_value=self.tty), \
                patch.object(helper.getpass, "getpass", side_effect=self.answers) as prompt, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            actual = helper.main(args)
        self.prompts = prompt.call_count
        log = out.getvalue()
        for key in KEYS:
            self.assertNotIn(key, log + repr(self.commands))
            self.assertNotIn(base64.b64encode(key.encode()).decode(), log + repr(self.commands))
        self.assertEqual(actual, code, log)
        return log

    def test_preview(self):
        self.monitoring.clear()
        output = self.invoke(BASE, 0)
        self.assertIn("redhat-ods-monitoring/usage-s3", output)
        self.assertIn("--server=" + SERVER, output)
        self.assertEqual((self.prompts, self.writes), (0, []))

    def test_apply_only_stdin(self):
        self.invoke(APPLY + ["--path-style"], 0)
        self.assertEqual((self.prompts, len(self.writes)), (2, 1))
        cmd, data = self.writes[0]
        self.assertIn("--server=" + SERVER, cmd)
        self.assertEqual(cmd[cmd.index("create"):], ["create", "-n", "custom-monitoring", "-f", "-", "-o", "name"])
        obj = json.loads(data)
        self.assertEqual(obj["metadata"], {"namespace": "custom-monitoring", "name": "usage-s3"})
        self.assertEqual(obj["type"], "Opaque")
        self.assertEqual({k: base64.b64decode(v).decode() for k, v in obj["data"].items()},
                         {"bucketnames": "dedicated-usage", "region": "us-east-1", "insecure": "false",
                          "endpoint": "https://s3.example.test:9000", "s3ForcePathStyle": "true",
                          "access_key_id": KEYS[0], "access_key_secret": KEYS[1]})

    def test_no_overwrite_or_forbidden_read(self):
        self.existing = True
        self.assertIn("already exists", self.invoke(APPLY))
        self.assertEqual(self.prompts, 0)
        self.forbidden = True
        self.assertIn("Access denied", self.invoke(APPLY))
        self.assertEqual((self.prompts, self.writes), (0, []))

    def test_incompatible_schema_and_storage(self):
        self.monitoring["usageLogs"] = {"storage": {"credentialMode": "token"}}
        self.assertIn("static S3", self.invoke(APPLY))
        self.assertEqual(self.prompts, 0)
        self.monitoring.clear()
        del self.fields["secretName"]
        self.assertIn("schema", self.invoke(APPLY))
        self.assertEqual((self.prompts, self.writes), (0, []))

    def test_bad_server_or_tls(self):
        for args in (BASE + ["--apply"], APPLY[:-1] + [SERVER + "/"]):
            self.assertIn("server", self.invoke(args))
            self.assertEqual(self.prompts, 0)
        self.insecure = True
        self.assertIn("TLS", self.invoke(APPLY))
        self.assertEqual((self.prompts, self.writes), (0, []))

    def test_unsafe_endpoint(self):
        for endpoint in ("http://example.com", "https://user:pw@host", "https://host?a=b", "https://host/dir", "https://[::1]other"):
            self.assertIn("HTTPS endpoint", self.invoke(BASE[:5] + [endpoint] + BASE[6:]))
        self.assertEqual(self.commands, [])

    def test_invalid_key_flag_redaction(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
            helper.main(BASE + ["--secret-access-key", KEYS[1]])
        self.assertNotIn(KEYS[1], output.getvalue())

    def test_no_tty_or_no_echo(self):
        self.tty = False
        self.assertIn("terminal", self.invoke(APPLY))
        self.assertEqual(self.prompts, 0)
        self.tty = True
        self.answers = helper.getpass.GetPassWarning
        self.assertIn("securely", self.invoke(APPLY))
        self.assertEqual(self.writes, [])

    def test_drift_after_prompt(self):
        def change_server(_):
            self.server = "https://different.example.test"
            return KEYS[0]
        self.answers = change_server
        self.assertIn("exact match", self.invoke(APPLY))
        self.assertEqual((self.prompts, self.writes), (2, []))

    def test_redact_create_error(self):
        self.fail_create = True
        self.assertIn("Create unconfirmed", self.invoke(APPLY))
        self.assertEqual(len(self.writes), 1)


if __name__ == "__main__":
    unittest.main()
