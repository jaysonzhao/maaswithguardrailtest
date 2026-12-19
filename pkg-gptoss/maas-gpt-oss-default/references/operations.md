# Verify the switch and troubleshoot

## Inspect live state

```bash
oc get llminferenceservice gpt-oss-20b -n oss-rails-lab -o json |
  jq '{stop:.metadata.annotations["serving.kserve.io/stop"],conditions:.status.conditions}'
oc get pods -n oss-rails-lab
oc get llminferenceservice gpt-oss-20b -n llm -o json |
  jq '{stop:.metadata.annotations["serving.kserve.io/stop"],replicas:.spec.replicas,conditions:.status.conditions}'
oc get maasmodelref gpt-oss-20b -n llm -o json |
  jq '{tenant:.status.resolvedTenantRef,phase:.status.phase,endpoint:.status.endpoint,conditions:.status.conditions}'
oc get aitenant models-as-a-service -n ai-tenants -o json |
  jq '{namespace:.status.tenantNamespace,gateway:.status.gatewayRef,checks:.spec.guardrails}'
```

The model switch uses the KServe stop annotation. The script applies a JSON patch with identity and version preconditions and server dry-run. A changed service fails the preconditions. The wait checks the KServe stopped state and the dedicated lab namespace for unfinished GPU pods, including init containers. This verifies pod release. It cannot guarantee GPU availability for a new pod because another workload can take the capacity.

If the default model remains Pending, inspect the actual reason before changing the cluster.

```bash
oc get pods -n llm -o wide
oc get events -n llm --field-selector type=Warning --sort-by=.lastTimestamp | tail -25
oc get httproutes.gateway.networking.k8s.io -n llm -o json |
  jq '.items[]|{name:.metadata.name,parents:.spec.parentRefs,status:.status.parents}'
oc get resourcequota -n llm
oc get nodes -o custom-columns='NODE:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu,DISK:.status.conditions[?(@.type=="DiskPressure")].status'
```

| Observation | Next check |
|---|---|
| Stop annotation set but KServe has not reported Stopped | Review controller conditions, installed KServe version and any reconciler that restores the previous state. Do not force-delete pods. |
| GPU pod remains in the lab project | Check its owner and termination status. The script leaves unrelated pods alone. |
| Insufficient GPU | Check other requests, reservations, GPU product labels, device plugin and available capacity. Allocatable counts are totals. |
| SchedulingGated | Review Kueue admissions, LocalQueue and quota in `llm`. A GPU becoming free may be insufficient. |
| Image pull or disk pressure | Inspect node storage, registry authentication and model artifact access. |
| LLM service Ready but reference Pending | Inspect its HTTPRoute parents and resolved AITenant. Verify the existing MaaS reference and gateway conditions. |
| Missing model on discovery | Use a default-tenant key with access to `llm/gpt-oss-20b`. Do not send a key to a different tenant. |
| Default API translation enabled | Keep input-only PII for compatible native demos. Do not change translation during a switch. |
| AuthPolicy or rate-limit policy is not enforced | Inspect Kuadrant, the default gateway and the policies reported by the GPT-OSS subscription. |
| NeMo is unavailable | Inspect the provider phase, workload namespace, events, container readiness and image storage. |

## Settings

The switch pins the tenant, model, project and default gateway. Prior environment settings for the old tenant cannot reroute it. `STOP_TIMEOUT` defaults to 600 seconds. `READY_TIMEOUT` defaults to 1800 seconds. Both are positive integer seconds. If the Gateway has several HTTPS listeners, set `DEFAULT_HOST` to the intended hostname from that Gateway. Use `CA_BUNDLE` for a private CA and `DEFAULT_KEY_FILE` for a protected file containing the default-tenant API key when using `smoke`.

The CLI accepts the exact name `gpt-oss-20b` or `publishers/llm/models/gpt-oss-20b` returned by the default model catalog. An ambiguous catalog stops the test. No raw key values are printed. Do not enable Bash tracing.

## Recovery

A failed switch never automatically restarts the old model. If the old model stopped successfully, correct the target issue and rerun `bash scripts/switch.sh switch`. Verify with `bash scripts/switch.sh verify`.

Only if the owner explicitly requests a rollback and there is capacity for the old service, remove the lab stop annotation. Check deployment conditions after the change.

```bash
oc annotate llminferenceservice gpt-oss-20b -n oss-rails-lab serving.kserve.io/stop-
oc wait -n oss-rails-lab --for=condition=Ready llminferenceservice/gpt-oss-20b --timeout=30m
```

The rollback command does not stop the default model. Never run both services when the cluster only has capacity for one. Coordinate any rollback with the owner of the shared `llm` service.
