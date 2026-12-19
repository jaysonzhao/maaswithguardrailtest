"""Compare validated probe rows with in-memory Tempo trace details. No raw span output."""
import base64
from dataclasses import dataclass
import re

PII, INJECTION = "pii", "prompt-injection"
SKEW_NS = 1_000_000_000


def _id(value, size):
    """Tempo may encode protobuf byte fields as base64 or OTLP hex."""
    if not isinstance(value, str):
        return None
    if len(value) == size * 2 and re.fullmatch("[0-9a-fA-F]+", value):
        raw = bytes.fromhex(value)
    else:
        try:
            raw = base64.b64decode(value, validate=True)
        except ValueError:
            return None
    return raw.hex() if len(raw) == size and any(raw) else None


def _number(value, default=0):
    if isinstance(value, (str, int)) and re.fullmatch("[0-9]{1,20}", str(value)):
        return int(value)
    return default


def _attrs(items):
    keep = ("service.name", "nemo.check", "nemo.phase", "nemo.stopped")
    attrs = {}
    for item in items or []:
        key = item.get("key")
        if key not in keep:
            continue
        v = item.get("value")
        if isinstance(v, dict):
            v = v.get("stringValue", v.get("boolValue"))
        if key in attrs:
            raise ValueError("Duplicate evidence attribute")
        attrs[key] = v
    return attrs


@dataclass(frozen=True)
class Span:
    trace: str
    sid: str
    parent: str
    start: int
    end: int
    check: str
    stopped: bool
    error: bool


def _span(tid, sid, parent, start, end, service, attrs, error):
    check = attrs.get("nemo.check")
    if service != "oss-nemo" or attrs.get("nemo.phase") != "input" or check not in (PII, INJECTION):
        check = None  # Retain IDs for ancestry, including intermediaries from other services.
    if check and "nemo.stopped" in attrs and not isinstance(attrs["nemo.stopped"], bool):
        raise ValueError("Expected a boolean stopped attribute")
    return Span(_id(tid, 16), _id(sid, 8), _id(parent, 8), start, end, check,
                attrs.get("nemo.stopped") is True, error)


def _spans(blob):
    doc = blob.get("trace", blob)
    for batch in doc.get("resourceSpans", doc.get("batches", [])):
        service = _attrs(batch.get("resource", {}).get("attributes")).get("service.name")
        for scope in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
            for s in scope.get("spans", []):
                code = (s.get("status") or {}).get("code")
                yield _span(s.get("traceId"), s.get("spanId"), s.get("parentSpanId"),
                            _number(s.get("startTimeUnixNano")), _number(s.get("endTimeUnixNano")),
                            service, _attrs(s.get("attributes")),
                            code in (2, "2", "ERROR", "STATUS_CODE_ERROR"))

    # Jaeger query results use per-trace processes and microsecond timestamps.
    for trace in doc.get("data", []):
        processes = trace.get("processes", {})
        for s in trace.get("spans", []):
            tid = s.get("traceID", trace.get("traceID"))
            service = processes.get(s.get("processID"), {}).get("serviceName")
            parents = [r.get("spanID") for r in s.get("references", [])
                       if r.get("refType") == "CHILD_OF" and r.get("traceID", tid) == tid]
            start = _number(s.get("startTime")) * 1000
            end = start + _number(s.get("duration"), -1) * 1000
            tags = s.get("tags") or []
            error = any(t.get("key") == "error" and t.get("value") in (True, "true") for t in tags)
            yield _span(tid, s.get("spanID"), parents[0] if len(parents) == 1 else None,
                        start, end, service, _attrs(tags), error)


def _linked(span, client, index):
    seen = set()
    while span:
        if span.sid in seen or span.sid == client:
            raise ValueError("Invalid span ancestry")
        seen.add(span.sid)
        if span.parent == client:
            return True
        span = index.get((span.trace, span.parent))
    return False


def _compare(number, row, index):
    tid, client = row["trace_id"], row["parent_id"]
    plan, case = row["plan"], row["case"]
    blocked = (plan, case) == ("premium", "injection")
    expected = (403, "injection block signal") if blocked else (
        200, "email placeholder observed" if case == "pii" else "chat completion")
    response_ok = (row["http"], row["signal"]) == expected

    matched, nearby = [], set()
    candidates, candidate_stops = set(), set()
    stale = 0
    for span in index.values():
        if not span.check:
            continue
        fresh = (0 < span.start <= span.end and row["start_ns"] - SKEW_NS <= span.start
                 and span.end <= row["end_ns"] + SKEW_NS)
        if span.trace == tid:
            if fresh:
                matched.append(span)
            else:
                stale += 1
        elif fresh:
            nearby.add(span.trace)
            candidates.add(span.check)
            if span.stopped:
                candidate_stops.add(span.check)

    checks = {s.check for s in matched}
    stopped = {s.check for s in matched if s.stopped}
    if blocked:
        rails_ok = stopped == {INJECTION}  # A stop can short-circuit PII.
    else:
        rails_ok = checks == ({PII} if plan == "free" else {PII, INJECTION}) and not stopped
    linked = sum(_linked(s, client, index) for s in matched)
    errors = sum(s.error and not (blocked and s.check == INJECTION and s.stopped) for s in matched)
    ok = response_ok and rails_ok and not stale and not errors
    print(f"{number} {plan} {case} client_trace_id={tid} client_parent_id={client}",
          f"HTTP={row['http']} response={'expected' if response_ok else 'review'}",
          f"same_trace_inputs={len(matched)} parent_linked={linked} stale_or_invalid={stale}",
          "checks=" + (",".join(sorted(checks)) or "none"),
          "stopped=" + (",".join(sorted(stopped)) or "none-observed"),
          f"unexpected_errors={errors} time_only_candidate_traces={len(nearby)}",
          "time_only_checks=" + (",".join(sorted(candidates)) or "none"),
          "time_only_stopped=" + (",".join(sorted(candidate_stops)) or "none"),
          "PASS" if ok else "REVIEW")
    return ok


def analyse(rows, blobs):
    """Return 0 only for fresh same-ID input evidence and expected HTTP signals."""
    index = {}
    try:
        for blob in blobs:
            for span in _spans(blob):
                if not span.trace or not span.sid:
                    if span.check:
                        raise ValueError("Missing rail ID")
                    continue
                if index.setdefault((span.trace, span.sid), span) != span:
                    raise ValueError("Conflicting spans")
        results = [_compare(i, row, index) for i, row in enumerate(rows, 1)]
    except (ValueError, TypeError, AttributeError, KeyError):
        print("REVIEW Invalid or conflicting trace evidence. Details withheld.")
        return 2
    return 0 if results and all(results) else 2
