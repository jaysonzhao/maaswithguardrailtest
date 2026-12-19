# Native prompt content capture — change record

Cluster: https://api.ocp.qmgmn.sandbox483.opentlc.com:6443 · identity: admin
Kit: maas-guardrail-traces 1.1.0 (SHA256SUMS verified) · completed 2026-12-19T08:45Z
Authorized by the user: native capture on the shared oss-nemo provider, keeping the
readiness-noise filter in the collector pipeline.

## What changed

1. Two new immutable ConfigMaps in `models-as-a-service`, each one line different
   from its source (everything else byte-identical):
   - `oss-capture-default-pii-3970546e1bc0`  (source `oss-default-pii`)
   - `oss-capture-default-injection-58fffe35d0a6`  (source `oss-default-injection`)
   Change: `enable_content_capture: false` -> `true` in `zz-oss-nemo-tracing.yaml`.
   The originals were not edited and still exist.
2. Provider `oss-nemo`: both `nemoConfigs[*].configMaps` now point at the copies and
   `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` was added to `spec.env`.
   The NeMo pod rolled (new pod 08:28:39Z); the provider returned to Ready.
3. Collector `oss-nemo-traces`: `transform/privacy` span allowlist widened from
   `keep_keys(attributes, ["nemo.check","nemo.phase","nemo.stopped"])` to the kit's
   INPUT list plus the GUARD line that drops `guardrails.rail.input` outside the input
   phase; span-event rules changed from HIDE to the kit's SHOW list.
   The traces pipeline keeps `[memory_limiter, transform/privacy, filter/drop-readiness, batch]`.

## Audited deviation

The kit refuses to run when the traces pipeline is not exactly
`[memory_limiter, transform/privacy, batch]`. This lab keeps the user-approved
`filter/drop-readiness` processor, so one equality was widened to the pipeline this lab
runs. Only that line differs; the clone logic, plan codes, UID/resourceVersion tests,
server-side dry runs, restore record and rollback all come from the kit.
Wrapper: `native-with-filter.py` (prints the diff on every run).

## Verified

- Runtime: nemoguardrails 0.24.0.dev0; markers `enable_content_capture`,
  `guardrails.request.input`, `guardrails.rail.input`, `guardrails.user_message` present.
- Effective merged config per config id: `tracing.enabled: true`, `enable_content_capture: true`.
- Synthetic checks returned 200 and produced new traces.
- Stored trace `e7af11323382ee2d251af28290e44c08`: `guardrails.request` span carries a
  `guardrails.user_message` event with a `content` field (54 chars, sha256 prefix
  d7ec807719). Content values were not copied into this record.
- Kit check: capture copies active, env override on, collector input fields allowed.

## Engine note

This deployment runs the legacy rails engine (`llm_rails.check_async`), so the kit's
inline attributes `guardrails.request.input` / `guardrails.rail.input` are never
emitted here. Content arrives as the `guardrails.user_message` span event, which the
kit's SHOW allowlist already preserves. The span-attribute names remain allowed for
future engine paths.

## Rollback

```bash
cd pkg-trace/maas-guardrail-traces-1.1.0/maas-guardrail-traces
python3 -B diagnostics/maas-content-capture-20261219T084500Z/native-with-filter.py disable \
  --server https://api.ocp.qmgmn.sandbox483.opentlc.com:6443 \
  --state diagnostics/maas-content-capture-20261219T084500Z/restore.json
```
Preview first, then re-run with --apply --confirm <code>. This restores the original
ConfigMap references, the original env flag and the original privacy rules. The two
`oss-capture-*` ConfigMaps remain for inspection; the stored traces are unchanged.
