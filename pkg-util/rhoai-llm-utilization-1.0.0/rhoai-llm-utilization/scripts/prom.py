#!/usr/bin/env python3
"""Read only aggregate result counts from an existing local Prometheus port forward."""

import argparse
import http.client
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

GPU = ("accelerator_gpu_utilization", "dcgm_gpu_utilization", "DCGM_FI_DEV_GPU_UTIL")
VLLM = ("kserve_vllm:num_requests_running", "kserve_vllm:num_requests_waiting", "kserve_vllm:kv_cache_usage_perc")
METRICS = GPU + VLLM
MAX_QUERY = 32 * 1024
MAX_BODY = 8 * 1024 * 1024

# Reject common browser export, shell command, request, and credential formats.
_UNSAFE = re.compile(
    r'(?im)^\s*(?:curl\b|wget\b|fetch\s*\(|(?:get|post|head|put)\s+/|(?:query|start|end|step)\s*=|HTTP/\d)'
    r'|(?:https?|file)://|\b(?:bearer|basic)\s+\S+|sk-(?:oai-|proj-|svcacct-)|sha256~'
    r'|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.|-----BEGIN .*PRIVATE KEY-----'
    r'|\b(?:authorization|(?:set-)?cookie|x-api-key|api[_-]?key|access[_-]?token|password|'
    r'client[_-]?secret|token)\b["\x27]?\s*[:=]'
    r'|"(?:log|entries|request|response|headers|cookies|postData|queryString|query)"\s*:'
    r'|[^\x09\x0a\x0d\x20-\x7e\u0080-\U0010FFFF]'
)


def validate_query(expression):
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("Expected one nonempty, decoded PromQL expression.")
    if len(expression.encode("utf-8", "replace")) > MAX_QUERY or _UNSAFE.search(expression):
        raise ValueError("Use only plain PromQL under 32 KiB. Remove all headers, credentials, URLs and browser exports.")
    return expression.strip()


def read_query(filename):
    try:
        file = Path(filename)
        if not file.is_file():
            raise OSError()
        with file.open("rb") as stream:
            raw = stream.read(MAX_QUERY + 1)
        if len(raw) > MAX_QUERY:
            raise OSError()
        expression = raw.decode("utf-8-sig")
    except (OSError, UnicodeError, ValueError):
        raise ValueError("Provide a regular UTF-8 text file up to 32 KiB.") from None
    return validate_query(expression)


def classify(status, error_type, message):
    """Map common upstream failures to fixed public labels without retaining error content."""
    text = (str(error_type) + " " + str(message)).lower()
    if status in (401, 403) or re.search(r'unauthori[sz]ed|access denied|forbidden|permission denied', text):
        return "permission"
    if "namespace" in text and re.search(r'query parameter|missing|required|must be|not (?:set|provided)|empty|prom-label-proxy', text):
        return "namespace"
    if re.search(r'many-to-(?:many|one)|one-to-many|duplicate series|matching labels must be unique|'
                 r'multiple matches|same labelset|group_left.*group_right', text):
        return "join"
    if status in (413, 429, 504) or re.search(r'too many|timeout|timed out|deadline exceeded|'
                                             r'too (?:large|long)|exceed|limit|max(?:imum)? number of points', text):
        return "limit"
    if re.search(r'parse error|cannot parse query|invalid (?:promql|regex|regular expression)|'
                 r'error parsing (?:regexp|expression|query)|unexpected (?:character|token|identifier)|'
                 r'unknown function|unclosed|unterminated|vector selector|syntax error|bad matcher', text):
        return "parse"
    if re.search(r'bad_data|parameter|invalid (?:time|step|start|end)|zero or negative|'
                 r'end timestamp|resolution|missing query', text):
        return "parameter"
    return "other"


def run_query(port: int, expression: str, *, minutes=30, step=60) -> dict:
    """Run one read-only range query against HTTP 127.0.0.1 only. Never follow redirects."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Choose a valid local port.")
    if type(minutes) is not int or not 1 <= minutes <= 1440 or type(step) is not int or not 1 <= step <= 86400:
        raise ValueError("Use 1 to 1440 minutes and a positive step up to 86400 seconds.")
    if minutes * 60 // step + 1 > 11000:
        raise ValueError("Reduce the time range or increase the step to at most 11000 points per series.")
    expression = validate_query(expression)
    end = int(time.time())
    post = urlencode({"query": expression, "start": end - 60 * minutes, "end": end,
                      "step": step, "timeout": "15s"}).encode("ascii")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request("POST", "/api/v1/query_range", body=post,
                     headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"})
        response = conn.getresponse()
        status = response.status
        output = {"status": status, "category": "other", "series": 0, "samples": 0}
        if 300 <= status < 400:
            return output
        raw = response.read(MAX_BODY + 1)
    except (http.client.HTTPException, OSError):
        raise ValueError("Cannot query the loopback endpoint. Verify the authorized Prometheus port forward.") from None
    finally:
        conn.close()
    if len(raw) > MAX_BODY:
        raise ValueError("Response over 8 MiB. Reduce the range or select fewer series.")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        if status >= 400:
            output["category"] = classify(status, "", raw[:2048].decode("utf-8", "replace"))
            return output
        raise ValueError("No Prometheus JSON reply. Check the local endpoint and protocol.") from None
    if not isinstance(body, dict):
        raise ValueError("Expected a Prometheus response object.")
    if status != 200 or body.get("status") == "error":
        output["category"] = classify(status, body.get("errorType", ""), body.get("error", ""))
        return output
    data = body.get("data")
    if (body.get("status") != "success" or not isinstance(data, dict) or data.get("resultType") != "matrix"
            or not isinstance(data.get("result"), list)):
        raise ValueError("Expected a successful Prometheus range response.")
    samples = 0
    for row in data["result"]:
        if not isinstance(row, dict):
            raise ValueError("Unexpected Prometheus series format.")
        for key in ("values", "histograms"):
            values = row.get(key, [])
            if not isinstance(values, list):
                raise ValueError("Unexpected Prometheus sample format.")
            samples += len(values)
    output.update(series=len(data["result"]), samples=samples, category="ok" if samples else "empty")
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", type=int, required=True, help="Port on 127.0.0.1 forwarded to a trusted Prometheus pod")
    parser.add_argument("--query-file", help="One decoded PromQL expression in a UTF-8 file, no headers or credentials")
    parser.add_argument("--minutes", type=int, default=30, help="Lookback in minutes, default 30")
    parser.add_argument("--step", type=int, default=60, help="Range step in seconds, default 60")
    args = parser.parse_args(argv)
    try:
        checks = [("panel-query", read_query(args.query_file))] if args.query_file else [(q, q) for q in METRICS]
        results = []
        for title, query in checks:
            result = run_query(args.port, query, minutes=args.minutes, step=args.step)
            results.append(result["category"])
            print(f"{title}  HTTP {result['status']}  {result['category']}  "
                  f"series={result['series']}  samples={result['samples']}")
        print("Direct backend check only. Verify the browser query, dashboard proxy and selected datasource separately.")
        if args.query_file:
            return 0 if results == ["ok"] else 2
        gpu = results[:len(GPU)].count("ok")
        vllm = results[len(GPU):].count("ok")
        print(f"GPU metric names with samples={gpu}/{len(GPU)}  vLLM controls with samples={vllm}/{len(VLLM)}")
        if set(results) - {"ok", "empty"}:
            print("Query errors detected. Inspect the categories above before inferring missing metrics.")
            return 2
        if vllm and not gpu:
            print("vLLM has samples. Check the installed GPU query, DCGM collection and metric mapping.")
        elif gpu and not vllm:
            print("GPU has samples. Check vLLM scrape targets and the installed recording rules.")
        elif not gpu:
            print("Neither family has samples. Confirm the backend, window and active deployments.")
        elif vllm < len(VLLM):
            print("Both families have samples. Check empty controls against the installed dashboard expressions.")
        else:
            print("Both families have samples. Compare expanded queries and the shared request path.")
        return 0 if gpu and vllm == len(VLLM) else 2
    except ValueError as exc:
        print("Stopped.", str(exc) if type(exc) is ValueError else "Invalid response.", file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print("Stopped. Local input or response error. Raw data withheld.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
