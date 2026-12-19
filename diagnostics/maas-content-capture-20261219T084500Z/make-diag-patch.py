import json
import subprocess

OUT = "/tmp/col-now.json"
subprocess.run(["oc", "get", "otelcol", "oss-nemo-traces", "-n", "nemo-observe", "-o", "json"],
               stdout=open(OUT, "w"), check=True)
d = json.load(open(OUT))
groups = d["spec"]["config"]["processors"]["transform/privacy"]["trace_statements"]
idx = [i for i, g in enumerate(groups) if g["context"] == "spanevent"][0]
print("spanevent group index", idx)
print("current statements:")
for s in groups[idx]["statements"]:
    print("   ", s[:110])
DIAG = [
    'keep_keys(attributes, ["content", "type", "text", "message", "body", "user_message", "guardrails.user_message", "final_transcript", "event"])',
]
ops = [
    {"op": "test", "path": "/metadata/uid", "value": d["metadata"]["uid"]},
    {"op": "test", "path": "/metadata/resourceVersion", "value": d["metadata"]["resourceVersion"]},
    {"op": "replace", "path": "/spec/config/processors/transform~1privacy/trace_statements/%d/statements" % idx,
     "value": DIAG},
]
json.dump(ops, open("/tmp/col-diag-patch.json", "w"), indent=1)
print("diagnostic patch written")
