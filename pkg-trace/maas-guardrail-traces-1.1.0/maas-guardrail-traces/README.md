# MaaS guardrail tracing with prompt content · 1.1.0

Start with [Show prompts in Observe → Traces](references/prompt-content.md). The package includes the full [SKILL.md](SKILL.md), [TraceQL filters](references/queries.txt) and [gateway recovery guide](references/gateway-traces.md).

The recommended synthetic CLI workflow can add the exact demo user prompt on a client span without changing the shared provider. Native NeMo input capture is optional, affects all clients on this provider and is intended for isolated synthetic lab traffic only.

## Test the download without cluster access

```bash
python3 -B scripts/client_span.py --run offline/synthetic-run.json
python3 -B scripts/verify.py --run offline/synthetic-run.json --files offline/synthetic-spans.json --content both
python3 -B -m unittest discover -s scripts
```

All sample timestamps and IDs are fictional. Never publish the sample ledger. Install optional dependencies from scripts/requirements-content.txt for the native YAML tests and live client export. Verify files with `shasum -a 256 -c SHA256SUMS` on macOS or `sha256sum -c SHA256SUMS` on Linux.
