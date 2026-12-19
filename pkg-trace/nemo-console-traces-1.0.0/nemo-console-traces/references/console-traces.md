# NeMo Guardrails in OpenShift Observe → Traces

This guide targets OpenShift 4.22 and OpenShift AI 3.6 with the GPT-OSS default-tenant demo. It uses the OpenShift console's distributed tracing UI plugin. The OpenShift AI Usage dashboard uses a different backend. This procedure leaves the Loki configuration alone.

## What you should see

One provider, `models-as-a-service/oss-nemo`, serves two checks in `oss-checks`. The toolkit instruments both configurations and uses the service name `oss-nemo`. The MaaS gateway calls NeMo’s `/v1/checks` API. A check does not necessarily make a model call. Expect a shared service with individual operations as reported by the runtime.

| MaaS subscription | Inherited PII | Prompt injection | Typical test |
|---|---|---|---|
| `gpt-oss-20b-free` | `default-pii` | No additional injection check | Send a synthetic email |
| `gpt-oss-20b-premium` | `default-pii` | `default-injection` | Compare the same email and a synthetic override request |

The collector receives OTLP/gRPC over TLS, discards unapproved span fields and exports through the authenticated Tempo gateway. The OpenShift console queries the selected Tempo tenant. The default storage tenant `nemo-guardrails` is independent of the MaaS tenant `models-as-a-service`.

**Impact.** Enabling tracing rolls the shared NeMo workload. One replica can mean a period of rejected requests. OpenShift AI 3.6 guardrails fail closed. Use an approved maintenance window, monitor availability and keep the rollback command ready. No gateway policy, subscription, model, Direct NeMo instance or shared vendor ConfigMap is edited.

## 1. Discover the cluster

Use Python 3.9 or later and a logged-in `oc` on Linux or macOS. No Python dependencies are needed. Run from the extracted toolkit directory. Treat reports as internal. The diagnostic never requires a MaaS key.

```bash
oc config current-context
oc whoami --show-server
python3 scripts/trace.py check
oc get csv -A -o custom-columns='PROJECT:.metadata.namespace,OPERATOR:.metadata.name,PHASE:.status.phase' \
  | grep -Ei 'cluster-observability|tempo|opentelemetry|rhods'
oc api-resources | grep -Ei 'uiplugins|tempomonolithics|tempostacks|opentelemetrycollectors|nemoguardrails'
```

Exit 2 from check means at least one review item, including components you have not installed yet. Exit 1 means the command stopped. Check permissions before interpreting a missing resource. Verify the existing model resolves to the default tenant, its reference is Ready and both plans are Active.

Install missing prerequisites from the OpenShift software catalog using supported channels for your release. Wait for all required operators to succeed.

| Operator | API or function |
|---|---|
| Cluster Observability Operator | `UIPlugin` type `DistributedTracing` |
| Red Hat OpenShift distributed tracing platform, Tempo Operator | `TempoStack` or `TempoMonolithic` |
| Red Hat build of OpenTelemetry Operator | `OpenTelemetryCollector` v1beta1 with gRPC exporter, bearer token auth and transform processor |
| OpenShift AI with TrustyAI and MaaS | Existing provider and working GPT-OSS demo |

Use an authorized platform administrator for the cluster-scoped resources. The collector belongs in a dedicated, access-controlled project. Create it only if absent and approved.

```bash
oc create namespace nemo-observe
```

Set the intended API URL explicitly after reviewing it. The following examples use Bash. Replace the sample URL. Each stage without `--apply` previews its requests through the API server. Writes use the exact URL and repeat the preview. Stop if a preview fails. A multi-resource stage is not transactional.

```bash
API=https://api.example.com:6443
TARGET=(--project nemo-observe --tempo-ns nemo-observe --tempo-name nemo --tenant nemo-guardrails)
```

## 2. Choose one Tempo path and register the console plugin

**Reuse an existing stack.** Prefer this path when you have an approved OpenShift-mode, multi-tenant Tempo backend. Substitute its namespace, name and tenant from `check`. The toolkit verifies the gateway Service owner and the live gRPC port. It will reuse the distributed tracing UIPlugin if one exists.

```bash
TARGET=(--project nemo-observe --tempo-ns tracing --tempo-name existing-stack --tenant existing-guardrail-tenant)
python3 scripts/trace.py backend "${TARGET[@]}"
python3 scripts/trace.py backend "${TARGET[@]}" --apply --server "$API"
```

**New lab instance.** Start with the original `TARGET` values. TempoMonolithic is Technology Preview in Red Hat distributed tracing 3.11. This option requests a 10 GiB PVC using the default StorageClass and creates the plugin if absent. Use only for an approved lab.

```bash
python3 scripts/trace.py backend "${TARGET[@]}" --lab
python3 scripts/trace.py backend "${TARGET[@]}" --lab --apply --server "$API"
```

**New TempoStack.** For a distributed deployment, prepare a dedicated supported S3 bucket and credentials Secret in the Tempo namespace. Review retention and capacity first. Use the original `TARGET` values and replace the example Secret name. Do not reuse a Loki storage Secret. The toolkit verifies Secret existence only.

```bash
python3 scripts/trace.py backend "${TARGET[@]}" --s3-secret tempo-s3
python3 scripts/trace.py backend "${TARGET[@]}" --s3-secret tempo-s3 --apply --server "$API"
```

After any one path, wait for the gateway and plugin. Omit creation flags for subsequent checks. The cluster-scoped plugin appears in **Observe → Traces** after reconciliation and a console reload.

```bash
oc get uiplugins.observability.openshift.io
python3 scripts/trace.py backend "${TARGET[@]}"
```

## 3. Prepare the collector and both configuration overlays

The pipeline stage creates a dedicated writer service account, tenant-scoped permissions, a receiver Service and serving certificate request, an ingress NetworkPolicy, an OpenTelemetryCollector and two small, immutable ConfigMaps. OpenShift service CA signs the receiver certificate. The collector uses its projected token and service CA to reach Tempo. It does not use the MaaS API keys.

The network rule selects the live provider's workload namespace and pod labels. In gateway mode the Deployment can be `redhat-ai-gateway-infra/models-as-a-service-oss-nemo`. Confirm the actual name shown by the checker. Check for other additive network policies and namespace egress restrictions. The receiver uses server TLS and network isolation, without mutual TLS. Access to the collector namespace should be restricted.

The default overlays go alongside the original catalog ConfigMaps in the DSCI applications namespace. The filenames are unique within each config directory. If the installed operator explicitly resolves additional user ConfigMaps in the tenant namespace, use `--config-ns models-as-a-service` consistently for the pipeline and subsequent provider stages. Never bypass an operator restriction or impersonate a catalog entry.

```bash
python3 scripts/trace.py pipeline "${TARGET[@]}" --output review-pipeline
python3 scripts/trace.py pipeline "${TARGET[@]}" --apply --server "$API"
oc -n nemo-observe get pods,svc,opentelemetrycollector
oc -n nemo-observe get endpointslice -l kubernetes.io/service-name=oss-nemo-otlp
```

Use an unused folder for `--output`. It writes JSON manifests for review, with no Secret contents. Keep the same flags for preview and apply, except the output folder. The default gRPC exporter component is `otlp`. For a build requiring the newer component name add `--exporter otlp_grpc` to pipeline, enable and verify before first creation. Do not blindly replace a collector that differs.

A cluster administrator can check the UI. For a named viewer, add `--reader USERNAME` to both pipeline commands only after reviewing permissions. This grants permission to read **every trace in the selected Tempo tenant**. The permission applies across instances using that tenant name. Keep tenant names unique. Console project discovery or other UI access may also require your approved viewer role.

**Optional receiver test.** With `pods/exec` permission run the following after the receiver has endpoints. It uses Python in the running NeMo container for an authenticated TLS server check and HTTP/2 negotiation. It sends no model request.

```bash
python3 scripts/trace.py tls "${TARGET[@]}"
```

If the normal service CA projection is absent, an approved existing in-container bundle can be selected with `--ca-path /verified/path/to/ca.crt` for pipeline, tls, enable and verify. That option uses `oc exec` to parse the certificate even during a preview. Use `tls` to confirm hostname and trust. If neither works, stop and resolve the trusted bundle with the operator owner. Never turn off verification.

## 4. Instrument the existing provider

The change appends one tracing-only YAML file to each configuration and adds OTLP environment entries to the custom resource. It keeps both built-ins and their original IDs. The procedure checks the live schema, validates the change using server dry run and protects the patch with UID and resource-version tests.

```bash
python3 scripts/trace.py enable "${TARGET[@]}" --output review-provider
python3 scripts/trace.py enable "${TARGET[@]}" --apply --server "$API"
python3 scripts/trace.py rollback "${TARGET[@]}"
oc -n models-as-a-service get nemoguardrails oss-nemo -w
```

The rollback command above is a preview. Stop the watch with Ctrl+C. Wait for the new deployment generation, all replicas, and the NeMo Ready phase. Then run the verification.

```bash
python3 scripts/trace.py verify "${TARGET[@]}"
```

If the operator merges or renames mounted ConfigMaps, verify that both live config directories contain `zz-oss-nemo-tracing.yaml` using a file-presence check. Example for a standard image, with the actual observed namespace, deployment and container substituted.

```bash
oc -n "$WORKLOAD_NS" exec "deployment/$DEPLOYMENT" -c "$CONTAINER" -- python3 -c \
'from pathlib import Path
for config in ("default-pii", "default-injection"):
 print(config, (Path("/app/config") / config / "zz-oss-nemo-tracing.yaml").is_file())'
```

The previous 2.0.1 migration verifier compares ConfigMap lists exactly. It can report intentional drift while tracing overlays are attached. Use this toolkit's verify command and roll back the overlays before rerunning that migration.

## 5. Generate evidence and open the integrated view

**Existing UI.** Open **Home → Guardrail Lab → Playground → MaaS gateway**. Enter the two corresponding dashboard keys. Try the safe, personal-data and prompt-injection examples. Use synthetic data only. Direct NeMo follows another service path.

**Sequential CLI demo.** This is easier to correlate than simultaneous UI requests. Preview first. Verify the gateway hostname against the HTTPS listener. Replace the example URL.

```bash
python3 scripts/probe.py
oc -n openshift-ingress get gateway.gateway.networking.k8s.io maas-default-gateway \
  -o jsonpath='{range .spec.listeners[*]}{.protocol}{" "}{.hostname}{" "}{.port}{"\n"}{end}'
python3 scripts/probe.py --send --gateway https://maas.example.com
```

For a private gateway CA add `--ca /trusted/ca.pem`. The probe requires a trusted interactive terminal and exact listener hostname. It reads Free then Premium dashboard keys without echo and refuses redirects. It performs two model discovery requests and up to six billable synthetic chats. The two keys must be selected correctly by their owner. The model list alone cannot confirm which plan a key belongs to. The script prints UTC timestamps, sampled client trace IDs, HTTP status, elapsed time and limited result signals. Do not share keys, raw response bodies or authorization headers.

**Optional span counters.** Before running probes, start this loopback-only port forward in another terminal. Verify the actual collector deployment name first. Stop it with Ctrl+C when finished.

```bash
oc -n nemo-observe port-forward --address 127.0.0.1 deployment/oss-nemo-traces-collector 18888:8888
```

In a separate terminal run `python3 scripts/counters.py --watch 180` and generate traffic during that window. Increases in accepted and sent spans show collector activity. Counts can include other requests. An unavailable metrics listener alone does not establish a tracing failure.

**OpenShift web console.** Select **Observe → Traces**, then the Tempo instance and its tenant. Set the last 15 minutes. Choose **Service Name** equal to `oss-nemo`. Open a recent trace and inspect the operation order and duration. Where the UI supports TraceQL, start with the broad query.

```text
{ resource.service.name = "oss-nemo" }
```

Use [queries.txt](queries.txt) for the narrower filters. When recognizable rail names or classifier attributes are present, the collector emits `nemo.check` as `pii` or `prompt-injection`. It keeps a normalized direction and a positive stop flag when supplied. A mask can succeed without stopping execution. A blocking rail can prevent later checks. An ordinary model refusal does not prove the injection detector fired.

A gateway or adapter may start a new trace. Use the UTC time and service if the client ID was not propagated. Do not claim one joined gateway, detector and model trace without matching trace IDs and parent links. A generic operation alone cannot identify which detector ran. Check for the shared provider first, then test both plans separately.

## 6. Troubleshoot and restore

| Symptom | Next check |
|---|---|
| Observe → Traces missing | Check Cluster Observability Operator, UIPlugin reconciliation, console reload and user permissions. |
| Instance or tenant missing | Confirm OpenShift multi-tenancy, unique tenant name, backend readiness, namespace visibility and reader permissions. |
| Overlay rejected or deployment stalls | Check NeMo events, additional ConfigMap policy and gateway mode. Use the targeted rollback while the baseline configuration still exists. |
| No accepted spans | Confirm the actual mounted files, environment, live TLS test, service selector, NetworkPolicies and the packaged NeMo server's SDK initialization for `/v1/checks`. |
| Accepted but no exports | Inspect the collector processor configuration and release compatibility. Check the Tempo gateway port, trust, bearer token, writer permission, tenant name and storage. |
| Exports increase but no UI rows | Verify time, tenant, viewer rights, backend ingestion and the broad service filter. Allow for ingestion delay. |
| Only generic spans | Check which attributes the runtime emits. Keep content capture off. Do not assign a subscription identity based on timing alone. |

The tracing YAML follows the documented Red Hat adapter pattern. The exact OpenShift AI 3.6 image, gateway-mode admission and ConfigMap resolution still require live confirmation. NeMo's library relies on the host application to initialize the OpenTelemetry SDK. If that image cannot export check spans, use a supported compatible build. Do not patch the generated Deployment or install packages inside running pods.

**Rollback.** Preview, review and then apply only if needed. This operation does not depend on a healthy collector. It removes the exact managed references, marker and environment entries, preserving other configuration. It refuses unexpected drift. Use the original collector project and CA path.

```bash
python3 scripts/trace.py rollback "${TARGET[@]}"
python3 scripts/trace.py rollback "${TARGET[@]}" --apply --server "$API"
oc -n models-as-a-service get nemoguardrails oss-nemo -w
```

Verify the baseline with fresh synthetic requests. This rollback intentionally leaves storage, telemetry infrastructure, access grants and trace history intact. Review the generated manifest inventory with the owner before decommissioning dedicated resources. Remove unneeded reader and writer bindings through the approved access workflow. Do not delete shared plugins, instances, claims, tenants or buckets.

## Privacy and reference material

The toolkit disables NeMo content capture in both YAML and environment. The collector normalizes span and event names, clears status text and limits attributes. It does not promise comprehensive anonymization of every runtime field, including links and trace state. Start with synthetic traffic and inspect a sample trace before approving production data. The shared provider can receive other subscriptions' traffic. Establish retention and access controls first.

- [OpenShift AI 3.6 release notes, MaaS guardrails](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/whats_new-red_hat_openshift_ai_3_6_release_notes)
- [Red Hat NeMo tracing configuration pattern, 3.5 section 1.2.8](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/html/enabling_ai_safety_with_guardrails/enabling-ai-safety-with-nemo-guardrails_nemo-guardrails)
- [Install the OpenShift distributed tracing UI plugin](https://docs.redhat.com/en/documentation/red_hat_openshift_cluster_observability_operator/1-latest/extend-coo_distributed_tracing_ui_plugin_install) and [use the integrated view](https://docs.redhat.com/en/documentation/red_hat_openshift_cluster_observability_operator/1-latest/observe-coo_distributed_tracing_ui_plugin_using)
- [Tempo tenant access control](https://docs.redhat.com/en/documentation/red_hat_openshift_distributed_tracing_platform/3.11/install-distr_tracing_tempo_configuring_permissions_tenants) and [TempoMonolithic](https://docs.redhat.com/en/documentation/red_hat_openshift_distributed_tracing_platform/3.11/get_started-distr_tracing_tempo_install_tempomonolithic_web_console)
- [OpenTelemetry transform processor](https://docs.redhat.com/en/documentation/red_hat_build_of_opentelemetry/3.11/reference-otel_processors_transform_processor)
- [NVIDIA NeMo content capture](https://docs.nvidia.com/nemo/guardrails/latest/observability/tracing/content-capture) and [check instrumentation](https://docs.nvidia.com/nemo/guardrails/latest/run-guardrailed-inference/using-python-apis/check-messages)
