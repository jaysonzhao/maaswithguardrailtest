---
name: deploy-maas-guardrails-demo
description: Migrate the GPT-OSS-20B demo on OpenShift AI 3.6 to the existing models-as-a-service default tenant and its Free and Premium subscriptions. Plan or safely retire the two old NeMo ExternalModels, lab model and rails-lab tenant, diagnose MaaS dashboard 503 errors, configure native tenant PII and Premium prompt injection, update Guardrail Lab in the OpenShift console and compare two manually generated MaaS API keys.
---

# Default-tenant GPT-OSS guardrails

Use this release for an existing OpenShift AI 3.6 MaaS cluster. Follow [the migration guide](references/migration-guide.md). Run from this directory with Python 3.9+, Bash, oc and jq. The combined release wraps the same commands in `bash run.sh`. Keep the matching console package alongside this directory or set `UI_DIR` to its trusted absolute path.

## Inspect first

1. Confirm the intended OpenShift server and user. Use a private working directory. For a read-only request run `bash scripts/maas.sh status` or `bash scripts/maas.sh plan`. Never infer a live result from the example data. When no cluster is connected, deliver the files and identify which actions still require cluster access.
2. Run `bash scripts/maas.sh check`. Compare the DNS listener with the trusted default gateway. Run `bash scripts/maas.sh check --gateway-host "$HOST"` as the affected login. Add `--ca /absolute/ca.pem` when required. Resolve a 503 separately using [the diagnosis and repair guide](references/repair-guide.md). Never guess database credentials, disable TLS, rotate keys or reinstall MaaS as a general fix.
3. Run `bash scripts/maas.sh plan` and review the server, surviving subscriptions, dependencies, deletion list, policy changes and retained items. Use `--plan NEWFILE` for a fresh file. Check for maintenance impact on all users of the default tenant. Retiring plans and the lab tenant can invalidate their API keys permanently. Confirm the caller has requested the removals before executing them.

## Handle a gateway-wide 503

When Envoy reports `wasm_fail_stream`, pause retirement and run `bash scripts/maas.sh rhcl --disk --repeat-after 60`. See [Kuadrant recovery](references/rhcl-recovery.md). Compare the RHCL CSV, liveness restarts, actual node placement, disk pressure, WASM EndpointSlices, proxy evidence and HTTPS health. Stabilize the source first. Never bypass policies or rotate user keys to address a missing filter. Verify management responses under the affected login before resuming.

## Execute the requested migration

- For an authorized migration including the UI, use `bash scripts/maas.sh apply --gateway-host "$HOST"` with the same plan filename. The wrapper runs a read-only UI check first and upgrades the console plugin only after verifying MaaS. Set `LAB_USER` to intentionally choose the console tester. Otherwise the wrapper preserves the existing named console tester or uses the current interactive login.
- The existing target is `llm/gpt-oss-20b`, resolved to `models-as-a-service`. The switch stops the verified old service in `oss-rails-lab`, checks for GPU release and resumes the existing default service if paused. Require its model reference to be Ready with an endpoint, both subscriptions Active and a matching Active access grant before retirement. If the target remains Pending, investigate it without deleting the stopped lab copy.
- Remove the two validated external stacks `ng-maas-privacy/guard-privacy` and `ng-maas-ticket/guard-ticket` and their dedicated grants. Retire inert preview entries only when proven. Resolve the old gateway using live references and ownership. Accept only the verified `rails-lab` or `rails-lab-gateway` identity. Remove the verified `rails-lab` demo dependencies and let the AITenant finalizers finish before retiring its gateway. Preserve projects, shared services, unrelated plans, credentials with unverified ownership, and fallback resources marked KEEP. Do not use wildcard deletes, force removal or manual finalizer edits.
- Reuse the built-in PII and injection configurations in `NemoGuardrails/oss-nemo` and the named checks in `AIGuardrail/oss-checks` in the default tenant namespace. Bind only `pii` at `ai-tenants/AITenant/models-as-a-service`. Preserve API translation. Use Input PII unless translation is explicitly off, in which case use Input and Output. Keep `gpt-oss-20b-free` unchanged. Attach only `prompt-injection` to Premium's exact `llm/gpt-oss-20b` entry. Do not replace subscriptions or change quotas, principals or any other model entry.
- For partial failure, inspect the reported stage and current resources. The operation is sequential. Resolve conflicts and create a fresh plan. If only the plugin failed, run `bash scripts/maas.sh ui --gateway-host "$HOST"`. Do not replay a recovery snapshot as an install manifest.

## Demonstrate and report

1. Run `bash scripts/maas.sh verify --gateway-host "$HOST"`. Compare the admitted definitions and bindings with **Settings → MaaS governance → Subscriptions**. Confirm API keys loads as the tester. Report retained or unresolved resources.
2. Open **OpenShift console → Home → Guardrail Lab → Configuration**. Check the shared tenant PII and the Premium-only injection binding. In **Playground**, use **MaaS gateway**, Free on A and Premium on B. The operator enters a separate dashboard-generated key for each subscription into the corresponding masked field. Never request keys in chat. Run the safe, synthetic personal data and injection examples. A refusal is a model response. Look for explicit guardrail evidence on B. Clear page keys.
3. For a private interactive terminal comparison run `bash scripts/maas.sh test --gateway-host "$HOST"`. Do not put keys in flags, files or environment variables. The optional Direct NeMo test in the plugin bypasses MaaS and cannot demonstrate subscription enforcement.
4. Report actual cluster, model, API, enrollment and test evidence separately. For offline regression checks use `python3 -B -m unittest discover -s scripts`.
