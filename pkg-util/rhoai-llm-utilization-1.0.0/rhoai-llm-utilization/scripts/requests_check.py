#!/usr/bin/env python3
"""Compare manually sanitized panel requests offline. Never supply a HAR or raw headers."""
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

import prom

MAX_BYTES = 1024 * 1024
RANGE = ("start", "end", "step")
FIELDS = {"panel", "status", "endpoint", "query", "namespace", "errorType", "error", *RANGE}
VARIABLE = re.compile(r"\$(?:[A-Za-z_]|\{)|\[\[[A-Za-z_]|\{\{\s*\.?[A-Za-z_]")
DURATION = re.compile(r"(?:(\d+)y)?(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?(?:(\d+)ms)?", re.ASCII)
SECONDS = (31536000, 604800, 86400, 3600, 60, 1, .001)
HINT = {
    "permission": "Check sign-in and the user's permission to read the selected metrics.",
    "namespace": "Compare the proxy namespace parameter with a single selected project.",
    "join": "Check join keys and uniqueness on the one side of the vector match.",
    "limit": "Check query limits. Try a shorter window or a larger step.",
    "parse": "Inspect expanded PromQL, label matchers and regex escaping.",
    "parameter": "Check decoded query and time parameters before changing collectors.",
    "other": "Inspect the dashboard proxy and upstream error locally.",
}


def unique_object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def load_rows(filename):
    path = Path(filename)
    if not path.is_file():
        raise ValueError
    with path.open("rb") as src:
        raw = src.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError
    rows = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(rows, list) or not rows:
        raise ValueError
    for row in rows:
        if (not isinstance(row, dict) or set(row) - FIELDS
                or row.get("endpoint") not in ("query", "query_range")
                or type(row.get("status")) is not int or not 100 <= row["status"] <= 599
                or not isinstance(row.get("panel"), str) or not row["panel"].strip()):
            raise ValueError
        for key, value in row.items():
            if key == "status":
                continue
            if key in RANGE and type(value) in (int, float) and math.isfinite(value):
                continue
            if not isinstance(value, str):
                raise ValueError
            # Screen every text field, including error details, before emitting any results.
            if value.strip():
                # A Prometheus parameter error can quote "query" immediately before a colon.
                screened = re.sub(r'(?i)parameter\s+"query"\s*:', "parameter query:", value) if key == "error" else value
                prom.validate_query(screened)
                if re.search(r"(?i)\b(?:sessionid|secret|refresh[_-]?token|auth[_-]?token)\s*[:=]", value):
                    raise ValueError
    return rows


def seconds(value, step=False):
    """Normalize numeric seconds, RFC3339 timestamps and Prometheus duration steps."""
    text = str(value)
    if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", text):
        number = float(text)
    elif step:
        match = DURATION.fullmatch(text)
        if not match:
            return None
        number = sum(float(n or 0) * unit for n, unit in zip(match.groups(), SECONDS))
    elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})", text):
        # Python 3.9 requires exactly 3 or 6 fractional digits and a numeric offset.
        text = re.sub(r"\.([0-9]+)", lambda m: "." + m[1][:6].ljust(6, "0"), text)
        try:
            number = datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except (OverflowError, OSError, ValueError):
            return None
    else:
        return None
    return number if math.isfinite(number) and (not step or number > 0) else None


def inspect_row(row):
    query = row.get("query", "")
    title = (row["panel"] + " " + query).lower()
    tags = []
    if "gpu" in title or "dcgm" in title:
        tags.append("GPU")
    if "running" in title or "waiting" in title:
        tags.append("running/waiting")
    issues = []
    if not query.strip():
        issues.append("missing query in evidence")
    elif re.search(r"(?i)%(?:7b|7d|22|28|29|5b|5d|24|3d)", query):
        issues.append("check for URL-encoded query")
    if any(VARIABLE.search(str(row.get(k, ""))) for k in ("query", "namespace", *RANGE)):
        issues.append("check unexpanded variables")
    if "namespace" in row and not row["namespace"].strip():
        issues.append("empty namespace, verify proxy scope")
    params = {"endpoint": row["endpoint"], "namespace": row.get("namespace")}
    if row["endpoint"] == "query_range":
        for key in RANGE:
            params[key] = seconds(row.get(key), step=key == "step")
            if params[key] is None:
                issues.append("missing or invalid " + key)
        if params["start"] is not None and params["end"] is not None and params["end"] < params["start"]:
            issues.append("end precedes start")
    failure = row["status"] != 200 or row.get("errorType", "").strip() or row.get("error", "").strip()
    if failure:
        category = prom.classify(row["status"], row.get("errorType", ""), row.get("error", ""))
        code = {400: "HTTP 400", 401: "HTTP 401", 403: "HTTP 403", 422: "HTTP 422",
                200: "HTTP 200 with error"}.get(row["status"], "HTTP issue")
        issues.insert(0, f"{code} ({category}). {HINT[category]}")
    return tags, params, issues


def report(rows):
    observations = [inspect_row(row) for row in rows]
    controls = [i for i, (_, _, issues) in enumerate(observations) if not issues]
    print(f"Rows={len(rows)}  HTTP 200 controls={len(controls)}  follow-up={len(rows) - len(controls)}")
    print("A 200 status alone cannot confirm samples. Verify the same datasource and session.")
    failed_tags = set()
    failed_panels = set()
    for i, (tags, params, issues) in enumerate(observations):
        title = " + ".join(tags) or "other"
        detail = ". ".join(part.rstrip(".") for part in issues) or "HTTP 200 control"
        print(f"Row {i + 1} [{title}] {detail}.")
        if not issues:
            continue
        if rows[i]["status"] == 400 and tags:
            failed_tags.update(tags)
            failed_panels.add(rows[i]["panel"].strip().casefold())
        peers = [j for j in controls if rows[i]["panel"].strip().casefold() != rows[j]["panel"].strip().casefold()]
        if not peers:
            print("  Capture a working peer panel under the same filters.")
            continue
        # Prefer a peer on the same endpoint, scope and time window.
        keys = ("endpoint", "namespace", *RANGE)
        peer = min(peers, key=lambda j: tuple(params.get(k) != observations[j][1].get(k) for k in keys))
        other = observations[peer][1]
        delta = [k for k in keys if params.get(k) != other.get(k)]
        comparison = "different or omitted " + ", ".join(delta) if delta else "recorded parameters match"
        if params["namespace"] is None and other["namespace"] is None:
            comparison += ", namespace scope unrecorded"
        print(f"  Peer row {peer + 1} shows {comparison}. Compare expanded selectors.")
    if len(failed_tags) == 2 and len(failed_panels) >= 2:
        print("Both families show HTTP 400. Check shared filters and proxy handling before GPU collection.")
    return 0 if len(controls) == len(rows) else 2


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print("Usage: python3 requests_check.py evidence.json")
        print(__doc__)
        print("JSON array, one object per panel. Required fields are panel, status and endpoint "
              "(query or query_range). Include query, namespace, start, end, step, errorType and error as available.")
        print("Exit 0 for clean HTTP 200 rows, 1 for rejected input, 2 for follow-up.")
        return 0 if len(args) == 1 else 1
    try:
        return report(load_rows(args[0]))
    except (OSError, ValueError, RecursionError, OverflowError):
        print("Rejected input. Use a sanitized UTF-8 JSON array up to 1 MiB with only allowed fields. "
              "Remove credentials, headers, URLs and browser exports.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
