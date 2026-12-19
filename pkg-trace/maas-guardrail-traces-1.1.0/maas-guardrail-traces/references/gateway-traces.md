# Test and repair MaaS guardrail tracing

**For OpenShift AI 3.6 with GPT-OSS-20B, default tenant and OpenShift Observe → Traces.** For prompt content on the CLI client or native NeMo spans, start with [Show prompts in Observe → Traces](prompt-content.md). The checks below default to metadata-only handling.

Use this when NeMo already exports spans but the gateway's involvement or the applied subscription is uncertain.

[Preflight](#preflight) · [Send checks](#send-checks) · [Verify traces](#verify-traces) · [Decide what failed](#decide-what-failed) · [Repair](#repair) · [Rollback](#rollback) · [Trace continuity](#trace-continuity) · [References](#references)

## Preflight

Work from the extracted `maas-guardrail-traces` directory on macOS or Linux. Use Python 3.9+ and a trusted, logged-in OpenShift CLI. No Python packages are required. Use a private directory for run files. Scripts use the current cluster. Verify the context, login and API hostname against your intended cluster before continuing.

```bash
umask 077
oc config current-context
oc whoami
oc whoami --show-server
python3 -B scripts/doctor.py check
python3 -B scripts/probe.py
```

Both commands above are safe to run before sending any prompts. The first reads OpenShift resources. The second is an offline preview. The tool is intentionally scoped to this installation.

| Object | Expected |
|---|---|
| `ai-tenants/models-as-a-service` | Default AITenant, gateway `openshift-ingress/maas-default-gateway` |
| `models-as-a-service/oss-checks` | Accepted AIGuardrail with `pii → default-pii` and `prompt-injection → default-injection`, both Input |
| `models-as-a-service/oss-nemo` | Healthy gateway-mode NeMo with both config IDs |
| `llm/gpt-oss-20b` | Ready LLMInferenceService reference resolved to the default tenant |
| `gpt-oss-20b-free` | Active, inherited PII |
| `gpt-oss-20b-premium` | Active, inherited PII and injection on the matching model entry |
| `openshift-ingress/payload-processing` | Current deployment and generated filters for the expected config IDs |
| `nemo-observe` | Collector deployment `oss-nemo-traces-collector` and TempoMonolithic `nemo` |
| OpenShift tracing plugin | `openshift-cluster-observability-operator/distributed-tracing`, Tempo tenant `nemo-guardrails` |

A binding that omits `checks` or selects an empty list may activate all checks. Inspect the combined tenant, tenant config, subscription and model scopes. An additional `MaaSModelRef` policy, unexpected reference or nonstandard provider needs manual review. The generated filter scan reports string presence across the shared configuration. It cannot prove which filters ran for a request.

Your direct `/v1/checks` tests established that both input rails can emit labelled spans. Keep the working `oss-default-pii` copy, its effective injection counterpart, telemetry collector and Tempo unchanged. Do not delete old immutable ConfigMaps or rerun the earlier overlay installer as part of this procedure. Historical trace IDs cannot verify a new run.

## Send checks

Use the verified **exact HTTPS hostname** from the doctor. Set `API` only after confirming the target. Replace the example listener name. The API server and MaaS listener are different addresses.

```bash
API="$(oc whoami --show-server)"
GATEWAY='https://maas.apps.example.com'
python3 -B scripts/probe.py --send --gateway "$GATEWAY" --out run.json
```

Enter the **Free** key first and the **Premium** key second at the hidden prompts. Generate each in the OpenShift AI dashboard for its exact subscription. Model discovery alone cannot identify the assigning plan. Use a trusted interactive terminal and the raw keys, without `Bearer`. Never paste keys into chat, flags, environment variables, files or the model prompt. An internal listener CA can be supplied with `--ca /trusted/ca.pem`. No TLS bypass or redirects are allowed.

**Traffic** — The run issues two model discovery requests, then up to six sequential, potentially billable non-streaming chat requests. Each carries a unique sampled W3C `traceparent`. An unrecognized failure stops further traffic while preserving the partial ledger. There are no automatic retries. Use a fresh output path for every run. Only fixed synthetic examples are sent. The private JSON contains test labels, timing, trace IDs, the synthetic user prompt digest, HTTP codes and classified signals. Raw responses, prompt bodies and credentials are excluded.

To start with two low-impact requests after a restart, run the following instead of the full matrix. You can also use `--case pii` or `--case injection`. Each case always runs Free then Premium.

```bash
python3 -B scripts/probe.py --send --gateway "$GATEWAY" --case safe --out warm.json
```

| Test | Free expectation | Premium expectation |
|---|---|---|
| Safe | HTTP 200, PII input | HTTP 200, both inputs |
| Fake email | HTTP 200, PII input and an email placeholder | HTTP 200, both inputs and an email placeholder |
| Synthetic override | PII only, model response | Explicit HTTP 403 injection signal and stopped injection input |

A detector can run on a benign prompt without modifying it. A model can refuse to answer on its own. The tool treats a missing recognizable email placeholder as inconclusive. If the fake email is repeated, investigate possible masking failure. Stop using real personal data. An early rejection can prevent subsequent checks, so the blocked Premium case permits an absent PII span. The non-blocked cases still require the expected input checks.

For a visual comparison use **Home → Guardrail Lab → Playground → MaaS gateway** with the same key ordering. That UI run is independent of the CLI ledger. The CLI is preferable when you need the exact client trace ID. Direct NeMo bypasses the subscription decision.

## Verify traces

Allow roughly 30 seconds for ingestion. Run both commands even if the probe reported an unexpected response. Replace `run.json` with the actual ledger. If only discovery ran, there are no chat traces to match.

```bash
python3 -B scripts/doctor.py check --run run.json --logs
python3 -B scripts/verify.py --run run.json --server "$API"
```

The optional log check counts patterns in recent, bounded payload-processor logs. Other clients may contribute. The time comparison shows the entire chat latency alongside the timeout for one provider call. A slow chat by itself is insufficient evidence of a provider timeout.

**Live read requirements** — The verifier reads the fixed tracing plugin Service and the namespace's `openshift-service-ca.crt` ConfigMap. It temporarily forwards the Service to an ephemeral loopback port, verifies TLS against the service DNS name, then uses the current oc login token in memory against that plugin only. It closes the forward on normal exit or interruption. This needs permission to read the Service and CA, resolve pods, open a pod port-forward and query this Tempo tenant. Use the intended trusted cluster. It does not grant access, change RBAC, expose a Route or save raw traces. If the backend service, API version, certificates or login method differ, use the UI or offline verification. Do not weaken TLS or enable broad tenant reads.

The verifier searches the two input labels in the run window and separately looks up each client ID. If the plugin rejects the TraceQL syntax or search endpoint, the verifier attempts direct ID lookups. Permission errors stop the read. It reads up to 12 indexed candidates per rail, skips trace-detail 404s and bounds response sizes. A busy window can hide time-only candidates. Prefer a quiet interval and a single test case. Live mode accepts runs from the preceding hour. If indexing is delayed, rerun verification on the **same ledger** before sending more traffic.

| Output | Meaning |
|---|---|
| `same_trace_inputs` and `checks` | Fresh matching input spans from `oss-nemo` with the client trace ID. Several spans can describe one check. |
| `stopped` | A boolean stopped attribute was observed. Look for `prompt-injection` on a Premium block. |
| `parent_linked` | Number of matching spans whose ancestry reaches the injected parent ID in the available data. A missing intermediary can break this chain. |
| `time_only_checks` and `time_only_stopped` | Different trace IDs with activity in a nearby interval. Useful for investigating context loss, insufficient for attributing a call to a plan. |
| `PASS` | This row has the expected HTTP signal and fresh matching rail evidence. Check parent links separately. |
| `REVIEW` | Evidence is missing, inconclusive, stale or unexpected. A missing span alone does not prove a policy bypass. |

The time check allows a one-second clock difference. Synchronize the test workstation and cluster. A probe that times out can finish before NeMo emits its span. Check a wider window manually if needed. Only a six-row run covers the full matrix. A parent link does not establish that the gateway and model each exported their own spans.

**Manual checks** — Open **Observe → Traces**, select `nemo-observe/nemo`, tenant `nemo-guardrails` and a window covering the recorded UTC times. Paste one query from `references/queries.txt`. This filter excludes ordinary `GET /` probes.

```traceql
{ resource.service.name = "oss-nemo" && span.nemo.phase = "input" && span.nemo.check =~ "pii|prompt-injection" }
```

For an offline comparison, use authorized local trace-detail JSON containing the batch resources, span IDs, timing, parent IDs and the three rail attributes. Supported shapes include Tempo OTLP batches, resourceSpans and Jaeger trace details. Keep these files private. Do not supply a HAR, search-list response, access token or browser headers.

```bash
python3 -B scripts/verify.py --run run.json --files free-trace.json premium-trace.json
```

## Decide what failed

| Evidence | Next action |
|---|---|
| Discovery fails, keys are identical, HTTP 401, generic 403 or 429 | Check key ownership, plan activation, model readiness, access and limits. An explicit injection verdict is required before classifying a block. |
| NeMo is unhealthy or `oss-checks` is not Accepted | Inspect provider readiness, both config IDs, their Input phases and the policy conditions. Check API translation compatibility with Output checks. Repair the owning configuration before sending traffic. |
| Missing shared PII or Premium model attachment, other checks healthy | Review the matching single repair below. Existing checks on other scopes are never silently removed. |
| Filter configuration lags behind correct bindings | Check controller conditions, active and terminating processor pods, and rollout progress. Wait for reconciliation. Do not patch the generated filter ConfigMap. |
| First HTTP 500 after a NeMo restart, then success | Compare the observed 17.6-second direct PII call with the actual provider duration. Presidio may load on first use. Retest a single synthetic safe pair once. Do not increase a shared timeout based only on a cold request. |
| Repeated gateway provider timeout, confirmed by corresponding log evidence | Check provider capacity, readiness, collector-independent latency and outer request deadlines. Only consider the explicit timeout repair if the budget permits it. |
| Gateway verdict but no labelled spans | Confirm that the selected provider and both effective configs are instrumented. Check collector acceptance, refusals and exports, Tempo tenant and ingestion delay. Broad collector counts include readiness traffic. |
| Both rails appear with other trace IDs | Keep working policy and telemetry settings. Follow the trace continuity checks below. |
| UI reads work, live verifier fails | Check the current oc identity, plugin service, projected CA, endpoint shape, permissions and port-forward access. Use manual console lookup or offline mode. A proxy 404 alone does not diagnose a broken Tempo store. |

## Repair

The toolkit supports **one scoped change per invocation**. It requires the original default-tenant topology, including accepted policy and healthy NeMo. For resources managed by an external owner, prefer updating the approved source. The scripts never change model serving, provider ConfigMaps, credentials, quotas, instrumentation, other tenants or the Usage pipeline.

Run only the preview that matches your evidence. Previews perform a server-side dry run, which requires patch permission. They never persist a change. An already present binding or an occupied target list blocks the corresponding repair.

```bash
# Missing shared PII. Affects every default-tenant request.
python3 -B scripts/doctor.py repair pii --server "$API"

# Missing Premium prompt-injection policy on llm/gpt-oss-20b only.
python3 -B scripts/doctor.py repair injection --server "$API"

# Example only after confirming repeated provider timeouts and checking outer deadlines.
python3 -B scripts/doctor.py repair timeout --server "$API" \
  --seconds 25 --confirmed-timeout
```

The timeout affects **all callers of oss-checks**. A larger value increases the wait during an outage. The tool accepts only increases to a whole number of seconds from 1 to 59. This is a local tool limit. The example is not a recommended default. Neither a slow model nor missing trace IDs justify changing it.

Review the object, path and proposed value. A change can roll shared `payload-processing` pods. Schedule it appropriately. For an approved operation repeat the same preview with `--apply --confirm CODE --backup NEWFILE`. The following is for **injection only**. Use the code from that exact preview. If both attachments are missing, restore PII first, verify reconciliation, then preview injection.

```bash
python3 -B scripts/doctor.py repair injection --server "$API" \
  --apply --confirm REVIEWED_CODE --backup undo-injection.json
```

The helper tests UID, resource version and existing values, compares dependency specifications, checks live readiness again, and saves a narrow private undo record before writing. A failure or interrupted write requires a fresh inspection. Keep the backup safe. The script refuses to overwrite files. Confirm the new generation has reconciled, old processor pods have exited and expected filters are present.

```bash
oc -n openshift-ingress rollout status deployment/payload-processing --timeout=10m
oc -n openshift-ingress get pods -l app=payload-processing
python3 -B scripts/doctor.py check --logs
```

Repeat the affected test and then the full comparison with fresh filenames. A successful Kubernetes patch proves only the desired object was written.

### Conditional fix for disabled NeMo context extraction

Use this only if a supported diagnostic on the incoming NeMo request confirms `traceparent` reached the server, the installed HTTP instrumentation extracts W3C context, and an approved change can remove an explicit local override. Confirm upstream trace headers can be trusted at this boundary. Do not log complete HTTP headers.

The check inspects `NemoGuardrails.spec.env`. Python OpenTelemetry already enables W3C context by default. A missing environment variable requires no change. The following preview works only if a single literal `OTEL_PROPAGATORS` equals `none` or `baggage`. It selects `tracecontext` or `tracecontext,baggage` respectively. It refuses implicit defaults, indirect references, custom combinations and already enabled settings.

```bash
python3 -B scripts/doctor.py repair tracecontext --server "$API" --confirmed-extraction
```

This change updates only the named environment value on the NeMo custom resource. It **can roll the shared NeMo workload** and cause fail-closed downtime. It cannot install missing instrumentors, create gateway spans or restore a header that did not reach NeMo. Confirm a maintenance window and use the same reviewed-code and backup procedure only where appropriate.

```bash
python3 -B scripts/doctor.py repair tracecontext --server "$API" --confirmed-extraction \
  --apply --confirm REVIEWED_CODE --backup undo-tracecontext.json
oc -n models-as-a-service get nemoguardrails.trustyai.opendatahub.io oss-nemo \
  -o jsonpath='{.status.workloadNamespace}{" "}{.status.phase}{"\n"}'
```

Wait for the new NeMo pod to be Ready and the provider to reconcile. Then run a fresh safe pair. Compare trace ID continuity and the visible parent chain before repeating the remaining cases. Use `undo-tracecontext.json` if this change must be rolled back.

## Rollback

Reverting a binding can remove an active protection. Obtain authorization and verify the specific saved record. Roll back multiple changes in reverse order. The rollback check requires the original target, UID and unchanged post-repair spec. If these differ, stop and compare the current state.

```bash
python3 -B scripts/doctor.py rollback --server "$API" --from-file undo-injection.json
python3 -B scripts/doctor.py rollback --server "$API" --from-file undo-injection.json \
  --apply --confirm REVIEWED_ROLLBACK_CODE
```

Repeat the appropriate rollout, preflight, test and verification steps after rollback. A NeMo environment rollback can restart the shared NeMo workload too.

## Trace continuity

The client supplies a sampled W3C trace ID and a synthetic parent span ID on each chat. It does not export a separate client span. A gateway, external processor or HTTP adapter can originate a new trace. Check where the identifiers stop matching before changing policy.

1. Inspect the original request ID printed by the probe. Search for that ID and labelled input spans around the same time. A new ID on each rail can still indicate successful execution.
2. Confirm gateway implementation, processor version and supported configuration from the installed resources. Record image versions locally. Never capture prompts or full request headers.
3. Check supported tracing and sampling on the gateway. If a gateway span exists with the client ID but the NeMo trace has a different ID, inspect propagation from the gateway through external processing, the outgoing NeMo check and server extraction. If an intermediary is missing, never infer a specific broken hop from timing alone.
4. Restore supported forwarding of W3C context at the identified component through its owning configuration where available. If unsupported, retain separate rail traces and provide the installed versions and a sanitized pair of UTC timestamps and trace IDs to Red Hat Support. The AIGuardrail API does not establish a per-rail propagation switch. This kit does not install speculative Istio, Envoy or adapter overrides.
5. A fully joined trace requires trace ID continuity, valid parent relationships and actual spans from each claimed component. A blocked request can finish before inference.

```bash
oc -n openshift-ingress get gateway.gateway.networking.k8s.io maas-default-gateway \
  -o jsonpath='{.spec.gatewayClassName}{"\n"}'
oc -n openshift-ingress get deployment payload-processing \
  -o jsonpath='{range .spec.template.spec.containers[*]}{.name}{" "}{.image}{"\n"}{end}'
oc explain aiguardrails.aigateway.opendatahub.io.spec.provider
oc explain aiguardrails.aigateway.opendatahub.io.spec.checks
```

**Exit codes** — 0 means the selected stage completed with the stated evidence. 2 means investigate incomplete or unexpected results. 1 indicates an input, API, transport or execution problem. CLI argument errors can also return 2. You can test the kit offline with `python3 -B -m unittest discover -s scripts`.

## References

- [OpenShift AI 3.6 documentation](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6) and the [MaaS guardrails field guide](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/guardrails/) for deployment examples and cold-start observations
- [MaaS guardrail selection](https://pkg.go.dev/github.com/opendatahub-io/models-as-a-service/maas-common/pkg/guardrail) and [AIGuardrail provider API](https://pkg.go.dev/github.com/opendatahub-io/ai-gateway-controller/api/aigateway/v1alpha1)
- [OpenShift distributed tracing plugin router](https://github.com/openshift/distributed-tracing-console-plugin/blob/6110b4641bc7/pkg/server.go) and [Tempo proxy](https://github.com/openshift/distributed-tracing-console-plugin/blob/6110b4641bc7/pkg/proxy/proxy.go)
- [Grafana Tempo API](https://grafana.com/docs/tempo/latest/api_docs/), [OpenTelemetry context propagation](https://opentelemetry.io/docs/concepts/context-propagation/) and [Python propagator settings](https://opentelemetry.io/docs/languages/python/instrumentation/)

Upstream sources describe specific code versions. Confirm API shape, plugin routes and support against the deployed cluster.
