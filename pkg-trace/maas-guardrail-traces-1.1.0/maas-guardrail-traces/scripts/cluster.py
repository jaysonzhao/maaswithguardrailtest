"""Minimal trusted OpenShift client. Suppress raw cluster output on failure."""
import json
import subprocess
from urllib.parse import urlsplit


class Stop(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Stop(why)


def quiet(cmd, data=None):
    try:
        job = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=45)
    except FileNotFoundError:
        raise Stop("Install oc and sign in to the intended cluster.") from None
    except subprocess.TimeoutExpired:
        raise Stop("oc timed out. Check live state before retrying a change.") from None
    if job.returncode:
        reason = next((s for s in ["Forbidden", "Unauthorized", "Conflict", "NotFound", "Invalid",
                                    "test failed", "not found", "x509", "connection refused"]
                       if s.lower() in job.stderr.lower()), "oc failed")
        raise Stop(reason + ". Review the selected cluster, permissions and API locally.")
    return job.stdout.strip()


class Cluster:
    def __init__(self, server=None):
        context = quiet(["oc", "config", "current-context"])
        need(context, "Select the intended oc context first.")
        self.cmd = ["oc", "--context=" + context]
        skip = self.run("config", "view", "--minify", "-o",
                        "jsonpath={.clusters[0].cluster.insecure-skip-tls-verify}")
        need(skip in ("", "false"), "Configure the trusted OpenShift API CA first.")
        url = self.run("whoami", "--show-server")
        parsed = urlsplit(url)
        need(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
             and not parsed.query and not parsed.fragment, "Expected a trusted HTTPS OpenShift API.")
        need(server is None or url == server, "API server mismatch. Confirm the intended cluster independently.")
        self.server = url
        self.cmd.extend(["--server=" + url, "--insecure-skip-tls-verify=false"])

    def run(self, *args, stdin=None):
        return quiet(self.cmd + ["--request-timeout=25s", *args], stdin)

    def get(self, kind, ns, name, optional=False):
        args = ["get", kind, name, "-o", "json"]
        if ns:
            args.extend(["-n", ns])
        if optional:
            args.append("--ignore-not-found=true")
        try:
            raw = self.run(*args)
        except Stop as exc:
            raise Stop("Read " + kind + "/" + name + " failed. " + str(exc)) from None
        if optional and not raw:
            return None
        doc = json.loads(raw)
        meta = doc["metadata"]
        need(meta["name"] == name and (not ns or meta["namespace"] == ns) and not meta.get("deletionTimestamp"),
             "Unexpected or terminating resource. Recheck " + kind + "/" + name)
        return doc

    def patch(self, target, ops, dry):
        kind, ns, key = target
        args = ["patch", kind, key, "-n", ns, "--type=json", "--patch-file=/dev/stdin", "-o", "json"]
        if dry:
            args.append("--dry-run=server")
        return json.loads(self.run(*args, stdin=json.dumps(ops)))
