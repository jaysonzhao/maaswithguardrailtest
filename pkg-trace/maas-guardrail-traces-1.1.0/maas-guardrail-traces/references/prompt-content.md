# Show prompts in OpenShift Observe → Traces

Use this add-on with the default-tenant GPT-OSS-20B gateway and the existing `nemo-observe/nemo` TempoMonolithic, tenant `nemo-guardrails`. It only affects new traces. Your previously captured trace IDs contain metadata. The removed text cannot be recovered from those traces.

[Choose a mode](#choose-a-mode) · [Prerequisites](#prerequisites) · [Show synthetic prompts](#show-synthetic-prompts) · [Native NeMo capture](#native-nemo-capture) · [Turn native capture off](#turn-native-capture-off) · [Troubleshooting](#troubleshooting)

## Choose a mode

| Goal | Where to look | Impact |
|---|---|---|
| Show the exact synthetic user prompt sent by this CLI, including the fake email before redaction | `maas-guardrail-demo` → `maas.chat` → `demo.prompt` | Adds client spans to Tempo. No provider, collector, policy or RBAC changes. Recommended for the shared default tenant. |
| Inspect what the NeMo server received during an actual gateway call, including Guardrail Lab UI requests | `oss-nemo` → `guardrails.request`, a labelled rail span, or a user-message event | Changes the shared NeMo and collector configuration. Only for an isolated lab using synthetic traffic. |
| Compare both | Publish the CLI client spans while native capture is active and verify with `--content both` | Requires both paths. A single joined trace also requires trace context propagation. |

**Privacy boundary.** The PII rail itself can see the text before masking. Treat captured inputs as raw, including conversation history, system messages and any embedded credentials. Do not assume that the request attribute is redacted. The traces are visible to authorized readers of this Tempo tenant and stay subject to its retention and backup policies. These tools do not grant access, change retention or remove historical data. Confirm who can read the tenant before publishing. Do not put real personal data or secrets in demo traffic.

## Prerequisites

Use macOS or Linux with a trusted oc login, Python 3.9+ and an approved package index. Run from the extracted directory. The metadata tools use standard Python. Optional content features use the supplied dependency file. With a disconnected environment, use your approved wheelhouse.

```bash
umask 077
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r scripts/requirements-content.txt
oc config current-context
oc whoami
oc whoami --show-server
python -B scripts/doctor.py check
python -B scripts/native.py check
```

Confirm the cluster API hostname and exact HTTPS listener for `openshift-ingress/maas-default-gateway`. In the commands below substitute the trusted MaaS hostname. Keep all run and recovery files private. Do not paste keys into chat, flags, environment variables or prompts.

```bash
API="$(oc whoami --show-server)"
GATEWAY='https://maas.apps.example.com'
WORK="$(mktemp -d "$HOME/maas-traces.XXXXXXXX")"
printf 'Keep this private recovery directory %s\n' "$WORK"
```

Preserve `WORK` across shells if native capture will be enabled. If the doctor flags broken policies or routing, first follow the [gateway runbook](gateway-traces.md). Metadata-only collector status before enabling is expected. The default trace publication path can operate without modifying NeMo.

## Show synthetic prompts

**1. Generate a fresh run.** Enter the two subscription keys at the hidden prompts, Free then Premium. This makes two discovery calls and up to six non-streaming, potentially billable gateway chats. For a shorter demo add `--case pii` to send just the fake-email pair. Each execution requires a new output path. For a private gateway CA use `--ca /path/to/trusted-ca.pem`.

```bash
python -B scripts/probe.py --send --gateway "$GATEWAY" --out "$WORK/run.json"
python -B scripts/client_span.py --run "$WORK/run.json"
```

The second command shows a local preview of the fixed synthetic user messages. The new ledger includes a SHA-256 digest of each user prompt, timestamps, trace and parent IDs and outcome metadata. The exporter checks the digest against the exact bundled case. It will reject old or incompatible ledgers. This confirms the text matches the case. It does not authenticate the ledger. Only publish your own unmodified run from this cluster.

**2. Publish once.** Requires existing Tempo tenant write permission, read access to the instance, Service and projected service CA and permission for a loopback port-forward. The current oc login authenticates to the TLS-verified `tempo-nemo-gateway.nemo-observe.svc` service. The MaaS keys are never sent to Tempo. Use a run less than an hour old.

```bash
python -B scripts/client_span.py --run "$WORK/run.json" --server "$API" --publish
```

The script exports a batch of OTLP CLIENT spans reconstructed from completed CLI calls. It uses each actual request's trace ID, sending span ID and elapsed interval. The original synthetic user prompt is resolved from the bundled test and checked against its digest. The system prompt, actual assistant response, headers and keys are excluded. There is no arbitrary text input. No operator-managed configuration is changed. This is an explicit write to trace storage. Inspect Tempo before retrying an uncertain export.

**3. Open the OpenShift web console.** Select **Observe → Traces**. Set instance `nemo-observe/nemo`, tenant `nemo-guardrails`, and a window covering the run. Remove any existing `oss-nemo` service filter and use this TraceQL query.

```traceql
{ resource.service.name = "maas-guardrail-demo" && span.demo.case = "pii" }
```

Open the trace, select the `maas.chat` span and expand its attributes or tags. Read `demo.prompt`, `demo.plan`, `demo.case` and `http.response.status_code`. For the injection example change the case to `injection`. Other queries are in [queries.txt](queries.txt).

**4. Verify independently.** Allow time for ingestion before reading the run through the existing OpenShift distributed tracing plugin.

```bash
python -B scripts/verify.py --run "$WORK/run.json" --server "$API" --content client
```

Look for both the per-row rail results and the content results. `demo.prompt=matched` confirms the synthetic text on the sender span. The verifier does not print prompt text from Tempo. If the gateway did not forward W3C context, the client span remains visible in its own trace. The NeMo rail spans can be on different IDs. In that case the overall check returns REVIEW even when the prompt was published successfully. Do not infer which rail ran from the sender span or a timestamp alone.

## Native NeMo capture

This path can capture prompts from your existing **Guardrail Lab → Playground → MaaS gateway** and other clients of the shared NeMo instance. The synthetic CLI export is independent and optional. The plugin itself does not require an upgrade for this path.

**Scope and risk.** Only continue in a dedicated lab or a verified maintenance window with other client traffic isolated, synthetic messages exclusively, authorized trace readers and approved retention. The `--lab-only` flag records your acknowledgement. It does not isolate the traffic. Native capture can include raw input from every request hitting `oss-nemo`. Changing the provider can roll its pod and cause fail-closed gateway errors. The collector can also restart. Keep traffic isolated through rollback and its verification.

**1. Check the runtime.** The following optional command uses `oc exec` to read package metadata and check for source markers. It prints only the version and marker presence. It does not install or modify anything in the pod. It requires a compatible Python executable, package metadata and an identifiable NeMo container.

```bash
python -B scripts/native.py check --runtime
```

Confirm your installed runtime supports `tracing.enable_content_capture` on the checks path. Marker presence is evidence of code availability only. If it is absent or the source is unavailable, verify the installed image with the operator owner or use the synthetic client path. Never patch generated Deployments or install packages in a running container.

**2. Prepare inactive copies.** Inspect the exact live `default-pii` and `default-injection` references. This process respects your forked `oss-default-pii` and does not edit your original maps, the vendor catalog or copies in `redhat-ai-gateway-infra`. It assumes tenant-local custom references and the standard catalog location for built-in names. If the applications namespace differs, add `--catalog-namespace NAME` consistently to prepare and enable.

```bash
python -B scripts/native.py prepare --server "$API" --lab-only
```

Review the new names. The preview uses server-side dry runs. Apply with its code. If the copies already exist and match exactly, skip this step.

```bash
python -B scripts/native.py prepare --server "$API" --lab-only \
  --apply --confirm PREPARE_CODE
```

The copies are immutable content-addressed ConfigMaps in `models-as-a-service`. They retain the existing data and change only the intended tracing settings. Existing plain YAML tracing blocks must use only the default OpenTelemetry adapter. Additional adapters and custom adapter settings stop the operation for review. Ambiguous sources and incompatible layouts stop for review. This stage alone does not switch the running provider.

**3. Enable.** The preview requires both inactive maps and the expected dedicated TLS collector. Keep the private state file available through rollback. A new enable uses a new state filename.

```bash
python -B scripts/native.py enable --server "$API" --lab-only --state "$WORK/restore.json"
```

Review the operations and maintenance impact. Apply using the new code from the enable preview.

```bash
python -B scripts/native.py enable --server "$API" --lab-only --state "$WORK/restore.json" \
  --apply --confirm ENABLE_CODE
```

The NeMo custom resource selects the prepared copies, each with `tracing.enable_content_capture: true`. The environment override `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` becomes `true`. The collector retains `guardrails.request.input`, `guardrails.rail.input` only on spans labelled `nemo.phase=input`, rail metadata and selected text fields on `guardrails.user_message` events. Other event attributes remain scrubbed. No dedicated completion, response body, API key or request header field is added. An input payload can itself contain previous replies or secrets.

Both resource changes use UID and resource-version tests. This is a two-resource update. An interrupted operation attempts recovery from matching saved state. Always check the outcome and retain the private file. If admission or the operator rejects custom maps, keep the original configuration and use the client path.

**4. Verify reconciliation.** Wait for the new NeMo pod and collector to become Ready, including termination of previous replicas. Inspect the installed workload namespace and deployments first. The commands below use the deployment names expected in this lab. Substitute the observed names if different.

```bash
oc -n models-as-a-service get nemoguardrails.trustyai.opendatahub.io oss-nemo \
  -o jsonpath='{.status.workloadNamespace}{" "}{.status.phase}{"\n"}'
oc -n redhat-ai-gateway-infra rollout status deployment/models-as-a-service-oss-nemo --timeout=10m
oc -n nemo-observe rollout status deployment/oss-nemo-traces-collector --timeout=5m
python -B scripts/native.py check
python -B scripts/doctor.py check
```

If a rollout stalls, revert immediately using the saved record. Send fresh synthetic messages through Guardrail Lab, or run the CLI for automated verification. Wait for ingestion before running the verifier.

```bash
python -B scripts/probe.py --send --gateway "$GATEWAY" --out "$WORK/native-run.json"
python -B scripts/verify.py --run "$WORK/native-run.json" --server "$API" --content nemo
```

Use `--content both` only after also publishing the synthetic client span for this same new run. The verifier checks for readable user input on matching service spans or legacy events. It reports the field type without displaying the stored value. The runtime can emit a rewritten prompt. Presence is not an assertion that the text is raw, masked correctly or equal to the original. If the gateway changes IDs, inspect nearby candidates manually.

**5. Find native content.** Clear the previous service filter, select the NeMo Tempo instance and tenant and paste this query.

```traceql
{ resource.service.name = "oss-nemo" && span.nemo.check =~ "pii|prompt-injection" }
```

Open the trace and inspect all relevant spans. For newer inline instrumentation inspect `guardrails.request.input` on `guardrails.request` and `guardrails.rail.input` on the labelled input rail span. For the legacy adapter, expand **Events** and look for `guardrails.user_message`. Older event attribute names vary. The allowlist preserves only known candidate text keys. Missing input fields must be reported as unverified. Do not disable the complete privacy processor.

## Turn native capture off

Keep other traffic isolated until the original specifications and pod states are verified. Use the original API address and the same private state file. Preview first and supply its new code.

```bash
python -B scripts/native.py disable --server "$API" --state "$WORK/restore.json"
python -B scripts/native.py disable --server "$API" --state "$WORK/restore.json" \
  --apply --confirm DISABLE_CODE
```

This restores the collector's original field restrictions, original ConfigMap references and original environment flag. If the NeMo object drifted and prevents the normal reversal, add `--collector-only` to both disable commands to restore just the original collector privacy rules, subject to the same drift checks. The provider may still produce raw content in that case. Resolve the remaining provider drift with the owner before accepting other traffic.

Repeat the rollout checks and `native.py check`. Confirm metadata-only mode and the original references. Use a new synthetic call to verify the absence of input content. The disabled path leaves inactive versioned ConfigMaps for inspection. Remove them only after confirming that no workload or rollback depends on them. Stored trace history is unchanged. The synthetic-client mode needs no rollback, simply stop publishing.

## Troubleshooting

| Symptom | Check |
|---|---|
| Only generic `nemo.operation` spans | Filter by `nemo.check` or the client service. Frequent readiness probes contain no user prompt. |
| Prompt visible, rail absent | Check gateway forwarding, policy execution and trace ID continuity. The CLI span represents only the sending client. |
| Trace fields still absent after native enable | Check actual runtime markers, operator reconciliation, deployed config references, collector status and span events. Content is engine-specific. |
| HTTP 403, invalid tenant or export denied | Verify the existing OpenShift identity and tenant authorization. The UI read role and the OTLP write role are distinct. Do not borrow a service account token or disable TLS. |
| ConfigMap or collector layout differs | Keep the active installation intact. Review the effective operator-managed resources and prefer client spans. |
| Metadata-only restore succeeded but text is still visible | Check the trace time. Restore affects future data only. Separate client spans, if published, remain visible until retention expires. |

## Technical references

- [NVIDIA NeMo Guardrails 0.24.0 capture semantics](https://docs.nvidia.com/nemo/guardrails/v0.24.0/observability/tracing/content-capture) and [current engine differences](https://docs.nvidia.com/nemo/guardrails/latest/observability/tracing/content-capture)
- [Red Hat OpenShift AI supported configurations](https://access.redhat.com/kb/rhoai-supported-configs)
- [OpenTelemetry Collector transform functions](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/main/pkg/ottl/ottlfuncs/README.md) and [OTLP export semantics](https://opentelemetry.io/docs/specs/otlp/)

Use the installed build as the final authority on emission, field names and support.
