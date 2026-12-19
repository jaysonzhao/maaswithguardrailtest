"""Synthetic fixtures only. No cluster or outside network."""
import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import utilization as u

NS = "test-monitoring"
SERVER = "https://api.example.test:6443"
OBJ = "dashboard-3-llm-utilization-admin"


def board(tab="Utilization"):
    def panel(title, metric):
        return {"spec": {"display": {"name": title}, "queries": [{"spec": {"plugin": {
            "kind": "PrometheusTimeSeriesQuery", "spec": {
                "query": metric + '{model=~"$model"}', "datasource": {"name": "scoped", "kind": "PrometheusDatasource"}
            }}}}]}}
    return {"apiVersion": "perses.dev/v1alpha2", "kind": "PersesDashboard",
            "metadata": {"name": OBJ.replace("utilization", tab.lower()), "namespace": NS,
                         "resourceVersion": "100", "uid": "unique", "ownerReferences": [{"kind": "Kserve"}]},
            "spec": {"display": {"name": "LLM " + tab},
                     "variables": [{"kind": "ListVariable", "spec": {"name": key, "allowMultiple": True,
                                    "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {}}}}
                                   for key in ("namespace", "model")],
                     "panels": {"gpu/a~": panel("GPU utilization", "accelerator_gpu_utilization"),
                                "q": panel("Requests waiting", "kserve_vllm:num_requests_waiting")}}}


def data():
    return {"metadata": {"name": "scoped"}, "spec": {"config": {"kind": "PrometheusDatasource",
            "spec": {"default": True, "proxy": {"spec": {"url": "https://data-science-prometheus-restricted",
            "secret": "SECRET-DONT-PRINT"}}, "queryParams": {"namespace": u.NSPARAM}}}}}


def change_query(candidate):
    key = next(k for k in candidate["fields"] if "gpu~1a~0" in k)
    candidate["fields"][key] = 'avg(accelerator_gpu_utilization{model=~"$model"})'


class Fixtures(unittest.TestCase):
    def test_datasource_layout(self):
        original = data()
        for ds in (original, {"metadata": original["metadata"], "spec": {"plugin": original["spec"]["config"]}},
                   {"metadata": original["metadata"], "spec": {"config": {"plugin": original["spec"]["config"]}}}):
            info = u.describe_ds(ds)
            self.assertEqual(info["namespace_param"], "queryparam")
            self.assertTrue(info["restricted_hint"])
            self.assertNotIn("SECRET", json.dumps(info))

    def test_variable_warnings_and_different_schemas(self):
        doc = board()
        doc["spec"]["variables"][0]["spec"]["customAllValue"] = ".*"
        del doc["spec"]["variables"][1]
        doc["spec"] = {"config": {"spec": doc["spec"]}}
        info = u.describe(doc, [u.describe_ds(data())], None)
        self.assertIn("wildcard", str(info["review"]))
        self.assertIn("undeclared", str(info["review"]))
        self.assertEqual(len(info["queries"]), 2)
        doc["spec"]["config"]["spec"]["variables"] = []
        self.assertIn("no namespace variable", str(u.describe(doc, [u.describe_ds(data())], None)))
        self.assertEqual(u.refs('${model:regex} $namespace $__all $other'), {"model", "namespace", "other"})

    def test_missing_variable_source_is_flagged(self):
        doc = board()
        pl = doc["spec"]["variables"][0]["spec"]["plugin"]
        pl["spec"]["datasource"] = {"name": "gone"}
        info = u.describe(doc, [u.describe_ds(data())], None)
        self.assertIn("variable datasource gone", str(info["review"]))
        self.assertEqual(info["sources"], ["scoped"])

    def test_unsupported_export_does_not_silently_pass(self):
        doc = board()
        doc["metadata"]["name"] = "llm-utilization"
        self.assertEqual(u.tab(doc), "utilization")
        with self.assertRaisesRegex(u.Stop, "prefixed"):
            u.snapshot(doc)
        doc = board()
        next(u.fields(doc))[2]["spec"]["query"] = ""
        with self.assertRaisesRegex(u.Stop, "Empty"):
            u.snapshot(doc)

    def test_guarded_patch_can_reverse_exactly(self):
        original = board()
        cand = u.snapshot(original)
        change_query(cand)
        ops, undo, new = u.plan(original, cand)
        self.assertEqual([a["op"] for a in ops], ["test", "test", "test", "replace"])
        self.assertIn("gpu~1a~0", ops[3]["path"])
        self.assertEqual(new["variables"], original["spec"]["variables"])
        current = deepcopy(original)
        current["spec"] = new
        restored = u.plan(current, undo)[2]
        self.assertEqual(restored, original["spec"])
        current["spec"]["duration"] = "3h"
        with self.assertRaises(u.Stop):
            u.plan(current, undo)

    def test_reject_unsafe_plans(self):
        doc = board()
        for key in ("name", "namespace", "uid", "expectedSpecHash"):
            cand = u.snapshot(doc)
            cand[key] += "other"
            change_query(cand)
            with self.assertRaises(u.Stop):
                u.plan(doc, cand)
        with self.assertRaises(u.Stop):
            u.snapshot(board("Traffic"))
        cand = u.snapshot(doc)
        for field in ("/spec/plugin", "/metadata/labels/a", "/spec/variables/1/spec/datasource"):
            obj = deepcopy(cand)
            obj["fields"][field] = "admin"
            with self.assertRaises(u.Stop):
                u.plan(doc, obj)
        with self.assertRaises(u.Stop):
            u.plan(doc, cand)
        cand["fields"][next(iter(cand["fields"]))] = "Bearer forbidden"
        with self.assertRaises(u.Stop):
            u.plan(doc, cand)

    @patch("utilization.oc")
    def test_refuse_wrong_target_or_insecure(self, oc):
        for replies in (["context", SERVER + ".invalid"], ["context", SERVER, "true"]):
            oc.side_effect = replies
            with self.assertRaises(u.Stop):
                u.Cluster().pin(SERVER)

    def cli(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = u.main(args)
        return code, stream.getvalue()

    @patch("utilization.oc")
    def test_read_only_inventory(self, oc):
        jobs = []
        def fake(*args, **kw):
            jobs.append(args)
            if "current-context" in args:
                return "test"
            if "logs" in args:
                return "bad_data SECRET-DONT-PRINT\n400 missing namespace"
            if "deployments.apps" in args:
                items = [{"metadata": {"name": "perses-test"}}]
            elif u.DSCI in args:
                items = [{"spec": {"monitoring": {"namespace": NS, "managementState": "Managed"}}}]
            elif u.DATA in args:
                items = [data()]
            else:
                items = [board(), board("Traffic"), board("Performance")]
            return json.dumps({"items": items})
        oc.side_effect = fake
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "result"
            code, log = self.cli("check", "--out", str(out), "--logs", "--queries")
            self.assertEqual(code, 0, log)
            report = u.readfile(out / "report.json")
            self.assertEqual(report["monitoring_namespace"], NS)
            self.assertEqual(len(report["comparisons"]), 2)
            self.assertEqual(report["logs"]["perses-test"]["namespace"], 1)
            self.assertEqual(len(json.loads((out / "queries.local.json").read_text())), 6)
            self.assertNotIn("SECRET", str(report) + log)
            self.assertNotIn('model=~', str(report))
            self.assertEqual((out / "report.json").stat().st_mode & 0o077, 0)
            self.assertEqual(self.cli("check", "--out", str(out))[0], 1)
            self.assertFalse(any("patch" in job for job in jobs))

    @patch("utilization.Cluster")
    def test_preview_apply_and_rollback(self, cls):
        client = cls.return_value
        original = board()
        live = deepcopy(original)
        client.get.side_effect = lambda *a: deepcopy(live)
        writes = []
        def fake(ns, key, ops, dry):
            entry = deepcopy(live)
            for op in ops:
                if op["op"] == "replace":
                    u.replace_existing(entry, op["path"], op["value"])
            if not dry:
                writes.append(True)
                live["spec"] = entry["spec"]
            return entry
        client.patch.side_effect = fake
        with tempfile.TemporaryDirectory() as folder:
            file, undo, again = [str(Path(folder) / x) for x in ("edit", "undo", "again")]
            args = ["--namespace", NS, "--dashboard", OBJ, "--file"]
            self.assertEqual(self.cli("export", *args, file)[0], 0)
            cand = u.readfile(file)
            change_query(cand)
            Path(file).write_text(json.dumps(cand))
            for cmd, src, dst, count in (("repair", file, undo, 1), ("rollback", undo, again, 2)):
                request = [cmd, *args, src, "--server", SERVER]
                code, text = self.cli(*request)
                self.assertEqual(code, 0, text)
                token = text.split()[-1]
                self.assertEqual(self.cli(*request, "--apply", "--confirm", "wrong", "--backup", dst)[0], 1)
                self.assertEqual(len(writes), count - 1)
                code, text = self.cli(*request, "--apply", "--confirm", token, "--backup", dst)
                self.assertEqual(code, 0, text)
                self.assertEqual(len(writes), count)
            self.assertEqual(live, original)


if __name__ == "__main__":
    unittest.main()
