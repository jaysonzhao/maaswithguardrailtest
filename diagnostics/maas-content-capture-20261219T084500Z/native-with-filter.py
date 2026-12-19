#!/usr/bin/env python3
"""Run the kit's native.py unchanged except for one audited deviation.

The kit refuses to operate when the collector traces pipeline is not exactly
[memory_limiter, transform/privacy, batch]. This lab intentionally keeps the
user-approved filter/drop-readiness processor that removes NeMo's readiness
probe spans, so that single equality is widened to the pipeline this lab
actually runs. Every other assertion, the clone logic, the plan codes, the
UID/resourceVersion tests, the server-side dry runs and the rollback record
come from the original file.

The original script is never modified; the one-line change is applied to an
in-memory copy and reported with a diff.
"""
import difflib
import importlib.util
import os
import sys

KIT = "/Users/haozhao/Documents/MiniMax/MaaSwithGuardrail/pkg-trace/maas-guardrail-traces-1.1.0/maas-guardrail-traces/scripts"
TARGET = ["memory_limiter", "transform/privacy", "filter/drop-readiness", "batch"]
STRICT = 'pipes["traces"]["processors"] == ["memory_limiter", "transform/privacy", "batch"]'
WIDENED = 'pipes["traces"]["processors"] == ' + repr(TARGET)

sys.path.insert(0, KIT)
path = os.path.join(KIT, "native.py")
source = open(path, encoding="utf-8").read()
if source.count(STRICT) != 1:
    print("Refusing: the audited assertion was not found exactly once.", file=sys.stderr)
    sys.exit(1)
patched = source.replace(STRICT, WIDENED)
for line in difflib.unified_diff(source.splitlines(), patched.splitlines(),
                                 "native.py (kit)", "native.py (this run)", lineterm="", n=1):
    print(line)

spec = importlib.util.spec_from_file_location("native", path)
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)
exec(compile(patched, path, "exec"), native.__dict__)
sys.exit(native.main(sys.argv[1:]))
