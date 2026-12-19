#!/usr/bin/env python3
"""Preview or create a static S3 Secret for an existing dedicated usage-log bucket."""
import argparse
import base64
import getpass
import ipaddress
import json
import re
import resource
import subprocess
import sys
import warnings
from urllib.parse import urlsplit

DSCI = "dscinitializations.dscinitialization.opendatahub.io"
DEFAULT_NS = "redhat-ods-monitoring"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


class Stop(Exception):
    """Message is safe to display. Never include command output or credentials."""


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Use --help. Enter credentials only at the hidden prompts.\n")


def dns(value):
    return len(value) <= 253 and all(re.fullmatch(LABEL, part) for part in value.split("."))


def https(value):
    try:
        url = urlsplit(value)
        host = url.hostname
        if not host or not value.startswith("https://") or url.path not in ("", "/"):
            return False
        if any(c in value for c in "@?#\\") or not re.fullmatch(r"[!-~]+", value):
            return False
        if url.port == 0 or url.netloc.endswith(":"):
            return False
        if ":" in host:
            return bool(re.fullmatch(r"\[[a-fA-F0-9:.]+\](?::[0-9]+)?", url.netloc) and ipaddress.IPv6Address(host))
        return dns(host)
    except ValueError:
        return False


def oc(step, *args, payload=None):
    # No shell or temporary files. Never propagate response bodies, stderr or raw exceptions.
    try:
        proc = subprocess.run(["oc", *args], input=payload or b"", capture_output=True,
                              timeout=40, check=False)
    except (OSError, subprocess.SubprocessError):
        raise Stop(step + " failed. Check oc, connectivity and object state before retrying.") from None
    if proc.returncode:
        if payload is not None:
            raise Stop("Create unconfirmed. Check Secret existence and admission policy before retrying.")
        hint = "Access denied. Check RBAC." if b"forbidden" in proc.stderr.lower() else "Check login, permissions and API availability."
        raise Stop(step + " failed. " + hint)
    return proc.stdout.decode().strip() if payload is None else ""


def target(expected):
    context = oc("Context lookup", "config", "current-context")
    if not context:
        raise Stop("Select an oc context first.")
    ctx = "--context=" + context
    server = oc("Server lookup", ctx, "whoami", "--show-server")
    if not https(server) or (expected is not None and expected != server):
        raise Stop("Expected an exact match to the current HTTPS API server.")
    insecure = oc("TLS check", ctx, "config", "view", "--minify",
                  "-o", "jsonpath={.clusters[0].cluster.insecure-skip-tls-verify}")
    if insecure not in ("", "false"):
        raise Stop("Configure a trusted cluster CA and enable TLS verification first.")
    return (ctx, "--server=" + server, "--insecure-skip-tls-verify=false")


def inspect(flags, name):
    def read(resource_name, *extra):
        return json.loads(oc("Read " + resource_name, *flags, "get", resource_name, *extra, "-o", "json"))

    items = read(DSCI)["items"]
    if len(items) != 1 or items[0]["metadata"].get("deletionTimestamp"):
        raise Stop("Expected one active DSCI.")
    dsci = items[0]
    version = dsci["apiVersion"].split("/")[-1]
    crd = read("customresourcedefinitions.apiextensions.k8s.io", DSCI)
    schema = next((v["schema"]["openAPIV3Schema"] for v in crd["spec"]["versions"]
                   if v["name"] == version and v.get("served")), {})
    for key in ("spec", "monitoring", "usageLogs", "storage"):
        schema = schema.get("properties", {}).get(key, {})
    fields = schema.get("properties", {})
    if not {"type", "secretName"} <= fields.keys() or "s3" not in fields["type"].get("enum", ["s3"]):
        raise Stop("Live DSCI schema does not confirm usageLogs.storage support for S3 and secretName.")
    if "static" not in fields.get("credentialMode", {}).get("enum", ["static"]):
        raise Stop("Live DSCI schema does not support static storage credentials.")
    monitoring = dsci["spec"].get("monitoring") or {}
    storage = (monitoring.get("usageLogs") or {}).get("storage") or {}
    if storage.get("type") not in (None, "", "s3") or storage.get("credentialMode") not in (None, "", "static"):
        raise Stop("Configured storage is not static S3. Review DSCI before continuing.")
    if storage.get("secretName") and storage["secretName"] != name:
        raise Stop("DSCI already references a different storage Secret. Review it before continuing.")
    ns = monitoring.get("namespace") or DEFAULT_NS
    if not re.fullmatch(LABEL, ns) or ns in ("default", "openshift", "kube") or ns.startswith(("openshift-", "kube-")):
        raise Stop("Refusing an invalid or reserved monitoring namespace.")
    namespace = read("namespaces", ns)
    if namespace["status"]["phase"] != "Active" or namespace["metadata"].get("deletionTimestamp"):
        raise Stop("The monitoring namespace must be Active.")
    if oc("Secret existence check", *flags, "get", "secret", name, "-n", ns, "--ignore-not-found", "-o", "name"):
        raise Stop("Secret already exists. Refusing to overwrite it.")
    return ns, namespace["metadata"]["uid"], dsci["metadata"]["uid"]


def hidden(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            value = getpass.getpass(prompt)
        except (OSError, EOFError, getpass.GetPassWarning):
            raise Stop("Could not read credentials securely from a terminal.") from None
    if not re.fullmatch(r"[!-~]{1,4096}", value):
        raise Stop("A credential was empty or contained unsupported characters.")
    return value


def run(argv=None):
    parser = Arguments(description=__doc__, allow_abbrev=False)
    for option in ("secret", "endpoint", "region", "bucket"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--path-style", action="store_true", help="Use path-style S3 addressing")
    parser.add_argument("--apply", action="store_true", help="Prompt privately and create once")
    parser.add_argument("--server", help="Exact oc whoami --show-server URL, required with --apply")
    args = parser.parse_args(argv)
    if args.apply and not args.server:
        raise Stop("--apply requires --server with the exact HTTPS API server URL.")
    if not dns(args.secret) or not https(args.endpoint):
        raise Stop("Use a DNS-compatible Secret name and HTTPS endpoint without credentials, path or query.")
    if not re.fullmatch(LABEL, args.region) or not (3 <= len(args.bucket) <= 63 and dns(args.bucket)) or re.fullmatch(r"\d+(\.\d+){3}", args.bucket):
        raise Stop("Use one valid S3 bucket name and region.")
    flags = target(args.server)
    state = inspect(flags, args.secret)
    ns = state[0]
    print(f"Target {flags[1][9:]}  Secret {ns}/{args.secret} (Opaque, static S3)")
    print(f"Existing bucket {args.bucket}  Endpoint {args.endpoint}  Region {args.region}  Path style {args.path_style}")
    if not args.apply:
        print("Preview only. No keys collected. Bucket access is untested. To create, add --apply " + flags[1])
        return
    if oc("Create permission check", *flags, "auth", "can-i", "create", "secrets", "-n", ns) != "yes":
        raise Stop("Cannot confirm permission to create Secrets.")
    if not sys.stdin.isatty():
        raise Stop("Run interactively in a trusted terminal. Piped credentials are refused.")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    values = {"endpoint": args.endpoint.rstrip("/"), "bucketnames": args.bucket, "region": args.region,
              "insecure": "false", "s3ForcePathStyle": str(args.path_style).lower(),
              "access_key_id": hidden("S3 access key ID (hidden): "),
              "access_key_secret": hidden("S3 secret access key (hidden): ")}
    if target(args.server) != flags or inspect(flags, args.secret) != state:
        raise Stop("Target changed during credential entry. Start again.")
    secret = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
              "metadata": {"name": args.secret, "namespace": ns},
              "data": {k: base64.b64encode(v.encode()).decode() for k, v in values.items()}}
    oc("Create", *flags, "create", "-n", ns, "-f", "-", "-o", "name", payload=json.dumps(secret).encode())
    print(f"Created Secret {ns}/{args.secret}. DSCI unchanged. Verify storage and usage-log reconciliation separately.")


def main(argv=None):
    try:
        run(argv)
        return 0
    except Stop as error:
        print("Stopped.", error, file=sys.stderr)
    except (KeyboardInterrupt, Exception):
        print("Stopped. Check the cluster state before retrying. Raw errors suppressed for safety.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
