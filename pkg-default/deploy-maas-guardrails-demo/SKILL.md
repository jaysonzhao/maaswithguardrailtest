---
name: deploy-maas-guardrails-demo
description: Check or enable MaaS on OpenShift AI 3.6, detect ExternalModel conflicts, show two labeled GPT-OSS-20B subscription previews in the default tenant, and test real NeMo PII and prompt-injection policies on rails-lab. Also deploy native guardrails in a compatible tenant or reuse a Ready model.
---

# GPT-OSS-20B subscriptions in the OpenShift AI dashboard

Use the default tenant `models-as-a-service` for the **dashboard preview**. Use `rails-lab` for the **live guardrail demonstration**. These are separate resources and requests. A preview row never proves enforcement.

Use Bash 4.4+, `oc`, `jq` 1.6+, `curl` 7.55+ and standard shell utilities from the extracted folder. On macOS, use current Homebrew Bash or the OpenShift web terminal. Check `oc whoami` and `oc whoami --show-server`. Use a context authorized to read the cluster inventory and manage demo resources. Do not enable shell tracing. For private TLS certificates, export `CA_BUNDLE` pointing to a trusted CA file.

## 1. Check for external models first

For an existing installation, start with a read-only inventory.

```bash
TENANT=models-as-a-service bash scripts/preflight.sh
```

| Exit | Meaning | Action |
|---|---|---|
| 0 | No external-model conflict detected in the selected tenant | Check remaining readiness and scope requirements before native deployment. |
| 3 | A conflicting external route or reference was found | Use the preview workflow and test on `rails-lab`. Keep native guardrails off this tenant. |
| Other nonzero | Inventory incomplete or invalid | Resolve the read error. Never treat it as an empty inventory. |

OpenShift AI 3.6 can return HTTP 401 or 403 for external model requests when an `AIGuardrail` is attached at any MaaS scope in their tenant. This includes checks on just one subscription. Inspect both the `inference.opendatahub.io` and legacy `maas.opendatahub.io` APIs, every gateway reference, resolved and explicit tenants, subscriptions and authorization policies. An omitted external gateway list selects the default gateway. Read [the version-specific sources](references/sources.md).

For the reported cluster, expect exit 3. The Ready external models `ng-maas-privacy/guard-privacy` and `ng-maas-ticket/guard-ticket` both resolve to the default tenant. The existing `llm/gpt-oss-20b` reference is Pending there and API translation is enabled. The separate `oss-rails-lab/gpt-oss-20b` reference was Ready in `rails-lab`. Refresh these observations locally.

## 2. Show the default-tenant preview

```bash
bash scripts/preview.sh plan
bash scripts/preview.sh apply
bash scripts/preview.sh status
```

The preview always selects `models-as-a-service` and targets the existing `llm/gpt-oss-20b` reference. Each command reruns the conflict check. This workflow explicitly handles exit 3 because its objects contain **no guardrail attachments**. Plan performs server dry-runs for missing resources and prints the proposed objects. Use `apply` for creation so that all ownership checks run. Never apply the printed list directly.

Open **Settings → MaaS governance → Subscriptions** as an OpenShift AI administrator. Clear filters and search for `preview-oss-`. The original eight rows should remain. The two additional rows are illustrative.

| Preview name | Tokens per minute | Priority | Live comparison in rails-lab |
|---|---:|---:|---|
| `preview-oss-pii-only` | 20,000 | 10 | `oss-pii-only` |
| `preview-oss-protected` | 30,000 | 20 | `oss-protected` |

The preview creates two empty OpenShift groups with tenant-specific names, one matching `MaaSAuthPolicy` and two `MaaSSubscription` resources. Keep both groups empty. Membership could grant access to the default model without the illustrated checks. The preview creates no API keys, additional GPU workload, NeMo binding or gateway. It leaves existing plans and both external models in place.

A Pending model reference is allowed for the preview only when it already resolves to the default tenant. The controllers can report Pending or Failed and admission can reject a plan. Review the report and [dashboard diagnostics](references/dashboard.md) if the rows do not appear. Do not point a default-tenant plan at the `rails-lab` model.

## 3. Demonstrate real enforcement

```bash
bash scripts/rails-lab.sh check
bash scripts/rails-lab.sh all
```

The wrapper pins the isolated tenant, gateway selection, project, service accounts and GPT-OSS-20B reference. It checks routing, model readiness, NeMo, the tenant PII binding, both subscriptions and the authorization policy. It reports configured PII phases. `check` creates no tokens. `all` issues separate short-lived keys and attempts to revoke them on exit. The CLI uses the same discovered model and identical synthetic requests for both subscriptions. It sends no requests to the preview subscriptions.

| Live test | oss-pii-only | oss-protected |
|---|---|---|
| Safe message | HTTP 200 completion | HTTP 200 completion |
| Synthetic email | Masked, original absent | Masked, original absent |
| Synthetic injection | HTTP 200 completion | HTTP 403 with prompt-injection evidence |

Expect eight passes including missing and invalid authentication, followed by two successful revocations. A model refusal on the PII-only path still demonstrates gateway admission. An unrelated 403 does not prove classifier enforcement. Observed echo masking does not independently establish which phase rewrote the email. Use `auth`, `safe`, `pii` or `injection` for a single comparison. Set `SHOW_OUTPUT=0` to hide model responses. Use only synthetic data.

## 4. Remove just the preview

```bash
bash scripts/preview.sh cleanup
```

Cleanup checks ownership, bindings and membership before removing the five preview objects. It leaves `rails-lab` and the pre-existing default-tenant resources intact. Stop if an object has changed and review the difference. Do not run the native workload cleanup to remove preview rows.

## Native deployment on a compatible cluster

For new installations or a tenant cleared of external-model conflicts, see [native deployment](references/native.md), [platform preparation](references/platform.md) and [operations](references/operations.md). The native workflow defaults to `models-as-a-service`. It can deploy a new GPT-OSS-20B model or reuse a Ready local reference without modifying that backend. It attaches tenant-wide PII and adds injection checks to the protected subscription. Never remove or migrate an external model, disable translation, widen access or change the shared gateway to make a demo pass.
