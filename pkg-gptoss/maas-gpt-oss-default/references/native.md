# Native NeMo enforcement on the default tenant

Use this path only after an administrator confirms that all services on the default tenant can inherit PII masking and that external routing conflicts have been resolved. The model switch and ordinary GPT-OSS smoke test are independent of this path.

## Readiness and scope

```bash
bash scripts/switch.sh verify
bash scripts/preflight.sh
bash scripts/maas.sh check
bash scripts/maas.sh render
```

Require a clear external inventory, a Ready `llm/gpt-oss-20b` reference resolved to `models-as-a-service` and a Ready LLMInferenceService of the same name. Confirm that the default gateway and its HTTPS listener are correct. The serving project and existing backend remain outside the native demo's ownership. Never apply the rendered list by hand. It omits runtime checks and the tenant binding.

The full workflow targets a configured OpenShift AI 3.6 deployment. If the platform needs separate bootstrap, consult [platform preparation](platform.md). Do not bootstrap an already healthy installation. Do not create a new model or change a default-tenant routing assignment.

## Run

```bash
export ACCEPT_TENANT_PII=models-as-a-service
export PII_MODE=input
bash scripts/maas.sh deploy
bash scripts/maas.sh status
bash scripts/demo.sh all
```

The first variable acknowledges the scope of the PII binding. It cannot bypass an external-model conflict. Applying PII changes the behavior of all default-tenant subscriptions, including existing free and premium plans. This workflow leaves their subscription definitions unchanged. If the owner wants both input and output PII checks, use `PII_MODE=both` only after verifying compatibility and confirming `spec.apiTranslation.enabled` is false. Output checks require nonstreaming requests.

The two service accounts live in `oss-models-as-a-service`. Their identity strings are distinct from the model reference namespace `llm`. The workflow checks target ownership and uses server-side validation. It does not create a second LLMInferenceService, edit the shared model or attach an unrelated gateway.

| Subscription | Inherited check | Additional check | Tokens per minute |
|---|---|---|---:|
| `oss-pii-only` | PII | None | 20,000 |
| `oss-protected` | PII | Prompt injection on input | 30,000 |

The client rechecks the controller and policy state before issuing one short-lived key per subscription. It uses the same default-tenant model and synthetic requests on both paths. Expect eight passes and two revocations. A refusal from the model on the PII-only path still indicates gateway admission. Only a classifier-specific HTTP 403 on the protected path counts as a successful block. Missing and invalid credentials must both be denied. Observing a masked email in an answer alone does not prove which phase rewrote it.

Use `bash scripts/demo.sh safe`, `pii`, `injection` or `auth` to select one comparison. Set `SHOW_OUTPUT=0` to suppress model excerpts. Never reuse an API key from the previous tenant.

## Cleanup

To remove only the preview, use `bash scripts/preview.sh cleanup`. To remove the live demo, first review whether other plans rely on the shared PII binding. Only with authorization to remove that protection run the following command.

```bash
ACCEPT_TENANT_PII=models-as-a-service REMOVE_DEMO=models-as-a-service bash scripts/maas.sh cleanup
```

The script removes only the owned demo subscriptions, service accounts, policy, NeMo provider, guardrail and exact PII binding. It leaves the service-account project, backend, original subscription definitions, default gateway, database, platform and stopped lab service in place. Do not delete a subscription without reviewing its key dependencies.
