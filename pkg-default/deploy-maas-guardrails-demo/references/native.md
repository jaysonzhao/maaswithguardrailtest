# Native enforcement in a compatible tenant

This deployment is an alternative to the dashboard preview. It changes live tenant policy. Do not use it in the reported default tenant while `guard-privacy` and `guard-ticket` are routed there. A subscription-level guardrail alone is also affected by the 3.6 external-model issue.

## Readiness

Verify the target cluster and ensure it runs OpenShift AI 3.6.x. Review [platform prerequisites](platform.md) and [the resource guide](operations.md). If MaaS is absent, prepare RHCL, Authorino TLS, user workload monitoring, GatewayClass and PostgreSQL 14+, then run `bash scripts/maas.sh enable`. That command can create a gateway and update the DSC. Skip it on a healthy platform.

```bash
export TENANT=models-as-a-service
bash scripts/maas.sh preflight
bash scripts/maas.sh check
```

Proceed with native deployment only if the inventory is clear and readiness checks pass. Recheck all affected applications and tenants. Never remove an external provider or change routing without a separately authorized migration. The script checks before any default-tenant deployment write, again before attaching tenant PII and before publishing access. Concurrent changes can still occur between reads and writes.

**Scope.** All models and plans on this tenant inherit the PII check. If existing local models will be affected, review the inventory with their owners. Only after accepting that change set `export ACCEPT_TENANT_PII="$TENANT"`. This setting cannot override external-model conflicts. Existing unrelated policies are preserved.

**PII phases.** The default is `PII_MODE=both`. All demo requests are nonstreaming. If `spec.apiTranslation.enabled=true`, the script stops when output checks are selected. Use `export PII_MODE=input` only if input-only masking is acceptable. This leaves model-generated personal data outside output masking. Preserve the existing translation setting.

## Choose one backend

For a new installation with no matching model, use the defaults.

```bash
export REUSE_MODEL=0 MODEL_NS=oss-models-as-a-service SA_NS=oss-models-as-a-service
```

This path creates a GPU-backed `LLMInferenceService` and `MaaSModelRef` with the cluster-provided CUDA runtime. Allow a real NVIDIA GPU with at least 24 GB VRAM as a lab planning estimate, preferably 48 GB. Check runtime support, available memory, scheduling and worker disk space. Fake Showroom GPUs cannot run inference.

To use an existing, Ready local GPT-OSS-20B model after the external conflict is resolved, set the actual model namespace and model reference name. For example, the following settings apply only when `llm/gpt-oss-20b` becomes Ready and resolves to the default tenant.

```bash
export REUSE_MODEL=1 MODEL_NS=llm MODEL_REF=gpt-oss-20b
export SA_NS=oss-models-as-a-service
export ACCEPT_TENANT_PII=models-as-a-service
```

Reuse verifies the reference, endpoint, tenant, backend kind and LLMInferenceService readiness. It keeps the two service accounts in a separate managed project and skips model creation, changes to the model project, and backend deletion.

## Deploy and test

```bash
bash scripts/maas.sh render
bash scripts/maas.sh deploy && bash scripts/maas.sh status && bash scripts/demo.sh all
```

The render command prints templates for review with example hostnames. Never apply this output directly. Keep exported settings consistent. For native enforcement, look for `oss-pii-only` and `oss-protected` in the default dashboard. Their configured guardrails are distinct from the `preview-oss-` rows. If the preview is no longer needed, remove it with `bash scripts/preview.sh cleanup`.

To provision a separate lab on another installation, set `TENANT=rails-lab` and `MODEL_NS=oss-rails-lab`, `SA_NS=oss-rails-lab` and `REUSE_MODEL=0` in a new shell. Additional tenant provisioning is Technology Preview and can create a billable load balancer. The default tenant must already be healthy. The workflow provisions a dedicated HTTPS Gateway and AITenant if missing, then checks that tenant before binding any guardrails. Only select an existing custom tenant with `USE_EXISTING_TENANT` after reviewing its ownership and scope. The reported lab already exists. Use the read-only check and test wrapper instead of deploying it again.

## Retire a native demo

Use the same settings as deployment. Review all consumers. Removing tenant PII affects every plan in the tenant. For a shared tenant review that impact independently before setting `ACCEPT_TENANT_PII` for cleanup.

```bash
REMOVE_DEMO="$TENANT" bash scripts/maas.sh cleanup
```

Only remove native demo resources that you have authorization to retire. The script checks ownership and references, preserves a reused backend and leaves the tenant, namespaces, gateway, Route, platform settings and database unchanged. Consider the cost of a retained gateway. For dashboard-only cleanup, use only `scripts/preview.sh cleanup`.
