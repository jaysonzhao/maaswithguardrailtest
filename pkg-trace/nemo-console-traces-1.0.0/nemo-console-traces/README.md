# NeMo console tracing toolkit 1.0.0

Run the read-only preflight from this directory with a logged-in OpenShift CLI and Python 3.9+ on macOS or Linux.

    python3 scripts/trace.py check

Read [the guide](references/console-traces.md) before selecting an existing Tempo instance, a new S3-backed TempoStack or the Technology Preview lab backend. The three stages are backend, pipeline and enable. The trace command defaults to server dry runs for changes. Use its --output option to review intended manifests. The rollback stage restores NeMo settings only.

For the integrated view, use OpenShift web console → Observe → Traces and [these filters](references/queries.txt). Use scripts/probe.py for an offline demo preview. Adding --send and a verified gateway runs the actual two-key tests. Use scripts/counters.py only with the dedicated collector port forward.

The examples directory contains illustrative YAML for review. The live tool discovers the selector, namespace, tenant and service port from your cluster. Do not apply static examples directly. No model, subscription, key or original vendor configuration is replaced.

Run the offline tests with the following command.

    python3 -B -m unittest discover -s scripts -p 'test_*.py'
