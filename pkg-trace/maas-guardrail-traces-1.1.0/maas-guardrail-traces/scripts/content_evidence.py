"""Check for captured user input without reporting arbitrary trace fields or values."""
import json

from correlation import SKEW_NS, _id, _number
from probe import CASES

CLIENT = "maas-guardrail-demo"
NEMO = "oss-nemo"
PROMPTS = dict(CASES)
NATIVE = ("guardrails.request.input", "guardrails.rail.input")
EVENT = "guardrails.user_message"
EVENT_KEYS = ("user_message", "message", "content", EVENT, "text", "body", "user_message.content")


def _strings(items, keys):
    """Only decode the string attributes needed for a specific evidence source."""
    result = {}
    for item in items or []:
        key = item.get("key")
        if key not in keys:
            continue
        if key in result:
            raise ValueError("Duplicate evidence attribute")
        value = item.get("value")
        if isinstance(value, dict):
            value = value.get("stringValue")
        result[key] = value if isinstance(value, str) else None
    return result


def _text(value):
    if not isinstance(value, str):
        return False
    token = value.strip().strip("[]<>{}() *_'\"").casefold()
    return token not in ("", "null", "none", "true", "false", "invalid", "empty",
                         "n/a", "redacted", "masked", "filtered", "removed", "omitted",
                         "unavailable", "truncated", "hidden", "suppressed")


def _messages(value):
    """A JSON envelope alone, system prompt or empty message is insufficient."""
    if not isinstance(value, str):
        return False
    try:
        messages = json.loads(value)
    except (ValueError, RecursionError):
        return False
    if isinstance(messages, dict):
        messages = messages.get("messages")
    return isinstance(messages, list) and any(
        isinstance(m, dict) and m.get("role") == "user" and _text(m.get("content"))
        for m in messages)


def _events(span):
    for event in span.get("events", []):
        if event.get("name") == EVENT:
            yield _strings(event.get("attributes"), EVENT_KEYS)
    for log in span.get("logs", []):
        fields = _strings(log.get("fields"), ("event",) + EVENT_KEYS)
        if fields.get("event") == EVENT:
            yield fields


def _evidence(service, span):
    if service == CLIENT:
        attrs = _strings(span.get("attributes", span.get("tags")), ("demo.plan", "demo.case", "demo.prompt"))
        case, plan = attrs.get("demo.case"), attrs.get("demo.plan")
        if plan in ("free", "premium") and case in PROMPTS and attrs.get("demo.prompt") == PROMPTS[case]:
            return (plan, case), frozenset()
    if service == NEMO:
        attrs = _strings(span.get("attributes", span.get("tags")), NATIVE + ("nemo.phase",))
        found = {key for key in NATIVE if _messages(attrs.get(key))}
        if attrs.get("nemo.phase") != "input":
            found.discard("guardrails.rail.input")
        if any(_text(event.get(key)) for event in _events(span) for key in EVENT_KEYS):
            found.add(EVENT)
        return None, frozenset(found)
    return None, frozenset()


def _spans(blob):
    doc = blob.get("trace", blob)
    for batch in doc.get("resourceSpans", doc.get("batches", [])):
        attrs = _strings(batch.get("resource", {}).get("attributes"), ("service.name",))
        service = attrs.get("service.name")
        for scope in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
            for span in scope.get("spans", []):
                yield (span.get("traceId"), span.get("spanId"), _number(span.get("startTimeUnixNano")),
                       _number(span.get("endTimeUnixNano")), service, span)
    for trace in doc.get("data", []):
        for span in trace.get("spans", []):
            service = trace.get("processes", {}).get(span.get("processID"), {}).get("serviceName")
            start = _number(span.get("startTime")) * 1000
            yield (span.get("traceID", trace.get("traceID")), span.get("spanID"), start,
                   start + _number(span.get("duration"), -1) * 1000, service, span)


def _compare(number, row, index, mode):
    client = False
    nemo, nearby, candidates = set(), set(), set()
    plan, case = row["plan"], row["case"]
    for (tid, sid), (start, end, labels, fields) in index.items():
        if not (0 < start <= end and row["start_ns"] - SKEW_NS <= start
                and end <= row["end_ns"] + SKEW_NS):
            continue
        if tid != row["trace_id"]:
            if labels or fields:
                nearby.add(tid)
                candidates.update(fields)
                if labels:
                    candidates.add("demo.prompt")
            continue
        if labels == (plan, case) and sid == row["parent_id"]:
            client = True
        nemo.update(fields)

    ok = (mode == "nemo" or client) and (mode == "client" or bool(nemo))
    print(f"{number} {plan} {case} content={mode}",
          "demo.prompt=" + ("matched" if client else "unproven"),
          "nemo_input=" + (",".join(sorted(nemo)) or "unproven"),
          f"time_only_candidate_traces={len(nearby)}",
          "time_only_unproven=" + (",".join(sorted(candidates)) or "none"),
          "PASS" if ok else "REVIEW")
    return ok


def analyse_content(rows, blobs, mode):
    """Evaluate each validated ledger row independently of rail outcomes."""
    if mode not in ("client", "nemo", "both"):
        return 2
    index = {}
    try:
        for blob in blobs:
            for tid, sid, start, end, service, span in _spans(blob):
                if service not in (CLIENT, NEMO):
                    continue
                key = _id(tid, 16), _id(sid, 8)
                if not all(key):
                    continue
                record = (start, end, *_evidence(service, span))
                if index.setdefault(key, record) != record:
                    raise ValueError("Conflicting evidence")
        results = [_compare(i, row, index, mode) for i, row in enumerate(rows, 1)]
    except (ValueError, TypeError, AttributeError, KeyError):
        print("REVIEW Invalid or conflicting content evidence. Details withheld.")
        return 2
    return 0 if results and all(results) else 2
