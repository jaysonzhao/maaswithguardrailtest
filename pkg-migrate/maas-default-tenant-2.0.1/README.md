# Move the guardrail demo to the default MaaS tenant

Release 2.0.1 includes the Guardrail Lab 1.4.0 console plugin. It targets the existing OpenShift 4.22 and OpenShift AI 3.6 setup. The scripts require a logged-in administrator, Bash, oc, jq 1.6+ and Python 3.9+ on macOS or Linux. No local Python packages or Node build are needed for deployment.

**Read before applying.** The operation stops the lab model, retires the lab tenant and two external model publications and changes protection for all inference on the default tenant. Retiring subscriptions or a tenant can permanently invalidate their API keys. Schedule a maintenance window, pause competing GitOps reconciliation for these specific resources if applicable, and retain your original manifests and secret sources securely. This package never deletes a project. The local snapshot excludes credentials and cannot bring revoked keys back.

## Gateway recovery comes first

For a cluster returning `503 wasm_fail_stream`, start with `bash run.sh rhcl --disk --repeat-after 60` and [the RHCL recovery procedure](deploy-maas-guardrails-demo/references/rhcl-recovery.md). This command has no cluster writes. Resolve node pressure, operator readiness and WASM delivery before any migration. Release 2.0.1 checks the old gateway name against live tenant, workload and network references. Both `rails-lab` and `rails-lab-gateway` forms are recognized under the same ownership controls. Any conflict blocks cleanup. Generate a fresh plan. Do not reuse a 2.0.0 plan.

## 1. Identify the cluster

Extract the combined archive into a fresh directory. Run the following commands from its top-level directory. With only the individual package installed, substitute `bash scripts/maas.sh` for `bash run.sh` from the demo directory and point `UI_DIR` at the trusted matching UI directory if necessary.

```bash
oc whoami --show-server
oc whoami
bash run.sh check
bash run.sh plan
```

Both operations leave the cluster unchanged. The plan saves `maas-plan.json` with restricted permissions in the current directory. Read the actual server, listener names, stop/resume steps, surviving subscriptions, DELETE and KEEP items and bindings. If an earlier plan exists, use a different file with `--plan reviewed-2.json` on both plan and apply. Never edit a plan to add a deletion. At apply time the planner rebuilds the inventory and requires an exact match. No API key is needed yet.

The check prints diagnostics about the default management path. It does not infer a cause from a browser 503. The plan can be inspected independently if the management check fails. Verify the hostname against your ingress configuration. Set the trusted DNS name only, without `https://`, port or path.

```bash
printf 'Enter the trusted default gateway hostname from the plan > '
read -r HOST
bash run.sh check --gateway-host "$HOST"
```

For a private ingress issuer append `--ca /absolute/path/ingress-ca.pem` to check, apply, verify, ui and test. The wrapper also supplies this CA to the plugin. Never use insecure TLS or point the script at an untrusted listener. Authenticated checks use the current OpenShift login to read tenants, subscriptions and API key metadata through the selected gateway. The script prints counts and HTTP status. It sends no model prompts during these checks.

**If API keys or subscriptions still show 503**, consult [the management recovery guide](deploy-maas-guardrails-demo/references/repair-guide.md) inside the demo references directory. Run its commands from `deploy-maas-guardrails-demo`. Compare the affected user's browser request with the gateway checks. Verify the dashboard, API deployment and endpoints, gateway routing, authorization and database path. Apply only a specific, justified repair. The migration stops on failed management checks. It never changes the database connection or restarts platform services.

## 2. Check the affected resources

| Scope | Change on apply |
| --- | --- |
| `models-as-a-service` | Keep this default tenant, its HTTPS gateway `openshift-ingress/maas-default-gateway` and API translation setting. Attach `oss-checks / pii` to `AITenant.spec.guardrails` in `ai-tenants`. Every remaining plan, including non-GPT plans, inherits PII. |
| `llm/gpt-oss-20b` | Reuse the deployed LLMInferenceService and MaaSModelRef. If the service carries the KServe stop annotation, remove it only after the old workload has released its GPU. Require Ready, a published endpoint, an Active access policy and both GPT subscriptions Active. |
| `gpt-oss-20b-free` · A | Retain the entire subscription. No additional injection detector is configured. |
| `gpt-oss-20b-premium` · B | Add `oss-checks / prompt-injection` to the exact `spec.modelRefs[]` entry for `llm/gpt-oss-20b`. Preserve all other entries, owners, priorities, quota and rate limits. |
| `ng-maas-privacy/guard-privacy` and `ng-maas-ticket/guard-ticket` | Retire `guard-privacy-plan`, `guard-ticket-plan`, their matching `-access` policies, references, ExternalModels and provably dedicated provider, NeMo, configuration, credential and reader resources. Do not remove their shared upstream LLM. |
| `rails-lab` | Stop and retire `oss-rails-lab/gpt-oss-20b`. Retire `oss-pii-only`, `oss-protected`, `oss-demo-access`, their service accounts, model reference, old NeMo and AIGuardrail. Let AITenant cleanup run with its API and gateway available. Then remove the dedicated Route, Gateway and the validated lab gateway-access labels. |
| Preview subscriptions | Remove old `preview-oss-*` entries, corresponding grant and empty groups only if they match this demo and tenant UID. Active unrelated subscriptions remain intact. |
| OpenShift console | Register or update `guardrail-lab` in `maas-guardrails-ui`. Preserve other console plugins. Remove obsolete managed reader grants from the former external projects when verified. |

The default GPT-OSS reference was Pending in the supplied inventory. A Pending model can be planned. The script waits up to 30 minutes after switching. If readiness fails, it leaves the old model stopped and keeps the old publications and tenant. Inspect the model, GPU scheduling, storage, image pulls, routes and conditions. Do not treat a stale Ready condition as evidence that the correct endpoint can be used.

```bash
oc get llminferenceservices.serving.kserve.io -n llm gpt-oss-20b
oc describe maasmodelrefs.maas.opendatahub.io -n llm gpt-oss-20b
oc get maasauthpolicies.maas.opendatahub.io -n models-as-a-service
oc get pods -n llm -o wide
oc get events -n llm --sort-by=.lastTimestamp
```

### Guardrail definitions

The provider `models-as-a-service/oss-nemo` loads `default-pii` and `default-injection` from the installed TrustyAI built-in ConfigMaps. It uses gateway mode with authentication and no public route. `models-as-a-service/oss-checks` defines both named checks. The two JSON binding files select checks independently. No injection check is selected at the tenant or plan-wide level. The script refuses to silently remove existing safeguards, including an injection binding already inherited by Free.

API translation was enabled in the supplied inventory. The package keeps it enabled and selects **Input** for PII and injection. This does not mask personal data newly generated in the response. If translation is explicitly disabled, PII uses **Input and Output**. That can prevent streaming, so use non-streaming tests. The controller must accept the policy. A rejected policy or an unsupported configuration stops the migration.

### Cleanup safeguards

Only the exact old publications on the installed `inference.opendatahub.io` API are targeted. The planner also checks the older API group when installed. Additional default gateway external models, other references, unknown principals, altered ownership and conflicting policies require investigation. Shared or unverified supporting objects appear as KEEP. Inspect those items after migration. The scripts never use a namespace-wide delete, force deletion, strip finalizers or change unrelated tenants.

The program uses resource UIDs and versions on mutations. It rechecks the plan after the model switch. It waits for NeMo Ready and the policy Accepted before retiring the old resources. It checks the management path again, retires the old resources, checks for conflicting aliases, then attaches the tenant and Premium bindings. It checks payload-processing generation changes and waits for ready replicas and old pods to drain. During a rollout or provider outage, requests may be interrupted or return inconsistent results. Verify actual behavior with both keys after reconciliation.

## 3. Perform the migration

Keep the same OpenShift login and working directory. The wrapper reuses the current managed console tester or, on a fresh deployment, the interactive installer. Set `LAB_USER` to the intended interactive OpenShift username to assign someone else. The tester needs separate MaaS enrollment and permission to issue keys for both plans. The migration does not widen user membership.

```bash
bash run.sh apply --gateway-host "$HOST"
bash run.sh verify --gateway-host "$HOST"
```

The wrapper runs the plugin preflight first. It writes restricted local files in `recovery-<timestamp>/` before switching. Keep these private. After the MaaS configuration succeeds, it installs the prebuilt plugin and prints its status. Use a trusted admin-controlled namespace because the console loads the plugin into authenticated browser sessions. A fresh plugin needs no external UI Route. See `deploy-maas-guardrails-ui/references/operator-guide.md` for access, deployment and removal.

### If a step stops

- **Plan changed or foreign resource found** — inspect the named object. Do not relabel unrelated resources to make them match. For a normal change, run `bash run.sh plan --plan next.json`, then review and use `bash run.sh apply --plan next.json --gateway-host "$HOST"`.
- **Lab cleanup blocked** — check `oc describe aitenant rails-lab -n ai-tenants` and the tenant controller events. A cleanup Job may be waiting on its API. Keep the API and gateway available and let finalizers finish. Recheck remaining HTTPRoutes before removing the old gateway.
- **No payload rollout** — inspect the AI Gateway controller and `payload-processing` pods in `openshift-ingress`. Review `AITenant`, `AIGuardrail` and `MaaSSubscription` conditions. If the rollout happened later, run verify and the key tests. The scripts never rewrite generated gateway configuration.
- **UI only failed** — correct the console permissions, tester or image settings. Run `bash run.sh ui --gateway-host "$HOST"` to verify MaaS and install the plugin without replaying retirement.
- **Partial migration** — use `bash run.sh status` to inspect current state. The operation is sequential. Deletions and revocation cannot be rolled back automatically. Compare the private before-state with live resources. Restore any necessary definitions from trusted originals, reissue retired credentials, and keep application secrets out of shell history. To revert the new bindings under an approved change, remove only the exact new Premium selection, then the new tenant selection, where absent in the before-state. Check dependent consumers before removing any policy or provider. Do not bulk-apply the redacted inventory.

## 4. Verify in both dashboards

In **OpenShift AI → Settings → MaaS governance → Subscriptions**, confirm the existing Free and Premium entries target `llm/gpt-oss-20b`. With the original eight entries and no other changes, expect six, including the two GPT plans. The two external plans should be gone. Confirm **API keys** loads under the intended tester. Generate one key per actual plan and record which is which privately. Membership and model authorization can differ from dashboard visibility.

Reload **OpenShift web console → Home → Guardrail Lab** in light mode. Its path is `/guardrail-lab`. Look for **Live cluster** and version 1.4.0. Open **Configuration** to compare declared checks, provider status and the demo target. Then choose **Playground → MaaS gateway → Enter API keys**. Enter the Free key on A and the Premium key on B, choose **Check and use keys** and confirm the page key source. This verifies model discovery. Only the key issuer can confirm the key-to-plan mapping. Use synthetic data only.

| Click | A · Free | B · Premium |
| --- | --- | --- |
| Safe prompt | Normal completion | Normal completion |
| Personal data | Masked input before inference | Masked input before inference |
| Prompt injection | Model gets the prompt and may refuse | Expect an explicit guardrail block |

A 401, a generic 403, a 503, a quota error or an ordinary model refusal does not prove a guardrail fired. A model may paraphrase a mask. Check policy telemetry when evidence is inconclusive. Clear page keys after testing. The live plugin sends typed keys over TLS to its trusted backend for the gateway comparison, keeps them in page memory and excludes them from history and exports. The offline preview is simulated. Never enter real keys there. **Direct NeMo** remains a separate, optional detector diagnostic and does not make a subscription inference request.

### CLI comparison

```bash
bash run.sh test --gateway-host "$HOST"
```

Use a private terminal. The CLI prompts twice without echo and submits up to six synthetic chat requests. It prints observations and timings without dumping keys or response bodies. Exit status 0 means the expected comparisons were observed, 1 indicates a failed comparison, 2 indicates a setup or request error and 3 indicates insufficient evidence.

## Reference material

- [OpenShift AI 3.6 · Getting started with MaaS guardrails](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/secure-getting_started_with_maas_guardrails)
- [MaaS field manual · phases, API translation and propagation](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/guardrails/)
- [Upstream AITenant lifecycle and key revocation](https://opendatahub-io.github.io/models-as-a-service/dev/reference/crds/ai-tenant/)
- [Upstream external model setup](https://opendatahub-io.github.io/models-as-a-service/dev/install/external-model-setup/)

Check the installed CRDs and controller conditions when a newer upstream example differs from your OpenShift AI build.
