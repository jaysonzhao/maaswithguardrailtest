---
name: deploy-maas-guardrails-demo
description: Switch OpenShift AI 3.6 MaaS to the existing llm/gpt-oss-20b on the models-as-a-service tenant, stop oss-rails-lab/gpt-oss-20b, verify serving, check external-model conflicts, and demonstrate dashboard subscriptions and NeMo guardrails when compatible.
---

# Use the existing GPT-OSS-20B in the default MaaS tenant

Use the model already deployed in `llm` for every inference request. Stop the old service in `oss-rails-lab` when the user requests the switch. Never deploy a second model, copy a reference across tenants or fall back to the lab gateway.

| Resource | Fixed target |
|---|---|
| AITenant | `ai-tenants/models-as-a-service` |
| Governance namespace | `models-as-a-service` |
| Gateway | `openshift-ingress/maas-default-gateway` |
| Existing LLMInferenceService and MaaSModelRef | `llm/gpt-oss-20b` |
| Previous service to stop | `oss-rails-lab/gpt-oss-20b` |
| Optional guardrail demo service accounts | `oss-models-as-a-service` |

Run commands from this folder with Bash 4.4+, `oc`, `jq` 1.6+, `curl` 7.55+ and standard Linux utilities. Use an OpenShift web terminal, Linux bastion or recent Homebrew Bash on macOS. Use the current authorized OpenShift context. For an internal CA, set `CA_BUNDLE` to the trusted PEM file. Never enable shell tracing or paste a credential into the chat.

## 1. Inspect before writing

```bash
oc whoami
oc whoami --show-server
bash scripts/switch.sh plan
```

The plan checks both ExternalModel API groups, reference routing and tenant policies. It verifies the default target and lists active GPU pods in the old project. It issues no tokens and makes no changes. Stop on incomplete inventory, a different target, an ambiguous tenant or an unexpected gateway.

The last supplied inventory showed `llm/gpt-oss-20b` Pending, `oss-rails-lab/gpt-oss-20b` Ready, API translation enabled and two Ready external models named `guard-privacy` and `guard-ticket` on the default tenant. Read the current output before acting. These historical values are not live status.

## 2. Stop the old service and switch

For an authorized switch, run this command. It interrupts inference on the old lab endpoint. There can be downtime while the default instance starts.

```bash
bash scripts/switch.sh switch
```

1. Verify the existing target model, its reference and tenant before stopping the old service. If the target already has `serving.kserve.io/stop=true`, dry-run its resume first.
2. Set `serving.kserve.io/stop=true` on `oss-rails-lab/gpt-oss-20b`. Use server dry-runs and UID and resource version checks. Preserve both model specifications, their replica counts, subscriptions, projects and gateways.
3. Wait for a KServe `Stopped` reason and zero active GPU-requesting pods in the dedicated lab project. Pending and terminating pods count. A missing lab service with no remaining GPU pods is already clear.
4. If necessary, remove only the target's stop annotation. Wait for the existing `llm/gpt-oss-20b` service and its MaaSModelRef to be Ready with a default-tenant endpoint. Never assume the Pending condition is caused by the GPU. Follow [diagnostics](references/operations.md) if the target stays unavailable.

Use `bash scripts/switch.sh stop` only when the request is limited to stopping the old model. It does not start the default model. A failure after the lab stops leaves it stopped. Do not restart the lab automatically.

## 3. Verify real inference through the default gateway

```bash
bash scripts/switch.sh verify
bash scripts/switch.sh smoke
```

`verify` is read-only. `smoke` prompts privately for a key with access to the default GPT-OSS model, such as an authorized `gpt-oss-20b-free` or `gpt-oss-20b-premium` key. For automation, set `DEFAULT_KEY_FILE` to a protected single-line file. Do not use an old lab key. The script discovers exactly one matching Ready model and requests a short HELLO response. It does not mint or revoke the supplied key. This test establishes default-tenant inference only.

## 4. Choose the safe dashboard demonstration

```bash
bash scripts/preflight.sh
```

| Exit | Meaning | Action |
|---|---|---|
| 0 | No external conflict found | Review tenant scope and model readiness before enabling native checks. |
| 3 | External model or unresolved external routing | Keep native bindings off the tenant. The model switch, basic inference and dashboard preview can still run. |
| Other nonzero | Incomplete verification | Stop and resolve the read error. |

OpenShift AI 3.6 documents HTTP 401 or 403 failures for external models when an AIGuardrail is attached at any scope in their tenant. Subscription-only checks also trigger this issue. Never remove, migrate or disable an existing external model to make the demo pass.

**When a conflict remains**, show the existing free and premium plans under **Settings → MaaS governance → Subscriptions**. If the user wants the two labeled previews, use [dashboard instructions](references/dashboard.md). The previews also target `llm/gpt-oss-20b`. They grant no users membership and never represent live guardrail enforcement.

```bash
bash scripts/preview.sh plan
bash scripts/preview.sh apply
bash scripts/preview.sh status
```

**Only after the conflict clears**, and with authorization for tenant-wide input PII masking, run the [native demonstration](references/native.md). The native deployment and tests recheck conflicts and stop on a mismatch. Use the same shell for these commands.

```bash
export ACCEPT_TENANT_PII=models-as-a-service
export PII_MODE=input
bash scripts/maas.sh deploy && bash scripts/demo.sh all
```

The native demo creates `oss-pii-only` and `oss-protected` on the default tenant with separate service accounts and a matching authorization policy. Only the second subscription adds prompt-injection detection. Input-only PII is the default because the reported tenant has API translation enabled. It does not mask model-generated personal data. Never disable translation to enable output checks.

Report what was actually verified, including lab stop state, remaining GPU pods, default service and reference readiness, any external conflicts, whether an inference request passed and whether any native guardrails were tested. See [sources](references/sources.md) for scope and limitations.
