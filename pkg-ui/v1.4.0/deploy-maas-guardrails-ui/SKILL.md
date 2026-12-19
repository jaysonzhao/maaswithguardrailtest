---
name: deploy-maas-guardrails-ui
description: Install or update Guardrail Lab as a native OpenShift web console dynamic plugin with a PatternFly 6 light layout on OpenShift 4.22 and OpenShift AI 3.6. Open in MaaS gateway mode and compare the same prompt on GPT-OSS-20B using two dashboard-generated API keys in masked page fields or optional mounted keys. Verify default-tenant PII for Free and Premium and a Premium-only prompt injection binding on the model, test PII and prompt injection, use Direct NeMo for optional diagnostics, troubleshoot access and remove the plugin safely. Also supports a standalone OpenShift Route or an offline preview.
---

# Guardrail Lab for the OpenShift web console

Run from the directory containing this file. Extract each release into a clean directory to keep old hashed JavaScript files out of the bundle. Follow [the operator guide](references/operator-guide.md) for access, validation and cleanup.

## Choose the deployment

- Prefer the native dynamic plugin for requests about the OpenShift web console. The navigation entry is **Home → Guardrail Lab** in the Administrator navigation. The direct path is `/guardrail-lab`. The OpenShift AI dashboard is a separate application.
- Version 1.4.0 uses the console’s PatternFly 6 theme tokens for the page header, tabs, test controls, comparison panels and history table. Verify it with the console in light mode. Leave the user’s theme and cluster branding unchanged. The offline preview uses light defaults and simulated data.
- The package includes compiled JavaScript, the SDK source, a lockfile and a server-side API. Fresh plugin installations use an internal HTTPS Service. They need no new Route, local Node.js, npm access or persistent port-forward.
- Use the existing cluster, default tenant `models-as-a-service`, and deployed `llm/gpt-oss-20b`. Finish the default-tenant migration and confirm the model is ready before demonstrating the live comparison. The UI installer does not change tenants, models, subscriptions, API translation or their guardrails.
- For an explicitly standalone deployment, use `bash scripts/lab.sh deploy` before installing the plugin. Use `WITH_ROUTE=1 bash scripts/plugin.sh install` for both. Preserve a previous managed Route during upgrades. For an offline simulation, run `node assets/app/server.js --sample`.

## Compare through MaaS by default

- A is `gpt-oss-20b-free` and B is `gpt-oss-20b-premium`. Clear legacy `PLAN_A` and `PLAN_B` overrides. These assignments are fixed. Confirm the two real subscriptions belong to the default tenant and target the existing ready model. Check which bindings actually differ. Plan names and two different keys alone cannot prove different enforcement.
- Prefer manual key entry in the live console. Have the operator generate one key for each displayed subscription in the OpenShift AI dashboard. Never ask them to paste credentials into chat, prompts, a shell command, the preview or a shared file. The operator enters them directly into the matching masked fields. Leave any mounted keys untouched.
- **Check and use keys** checks the current gateway, plan order, distinct inputs and model discovery for both keys. It sends no prompts. Confirm subscription identity when issuing the keys. Discovery proves access only. An accepted pair overrides both mounted keys for this page. The lab keeps it in page memory, posts it to the trusted backend for MaaS comparisons and excludes it from history and exports. **Clear page keys**, leaving the page or a reload discards it. Confirm the displayed source before the next run.
- Shared mounted keys are optional and required only for the separate gateway CLI test. If explicitly requested, use `bash scripts/keys.sh set` privately after installation. This changes the managed Secret and restarts the deployment. No page action writes a Secret or combines a typed key with a mounted key.
- The live page starts with **MaaS gateway** selected. Each comparison repeats discovery. Both keys must discover the same ready model before either chat request. Keep **Direct NeMo** independent. Never substitute a diagnostic result or sample data for a gateway test.

## Read the configuration

1. At **Configuration → Default tenant**, identify checks on `AITenant/models-as-a-service` and `MaaSTenantConfig/default-tenant`. They apply to both sides. Report any extra model reference scope only when present in the installed API.
2. For A and B, distinguish **From default tenant**, **Subscription · all models** and **Subscription · GPT-OSS-20B**. Read **Combined checks** and trace each row to its `AIGuardrail`, check name, phase, NeMo config ID and provider. An empty checks selection on a binding selects the whole policy. Repeated selections of the same check count once.
3. Flag missing access, unknown definitions, inactive plans and Pending models. Compare declared checks with observed results. If A and B have the same checks, explain that outcome. Never invent a PII or injection attachment. Use **Demo target** to check the visible configuration against the expected deployment. **Configuration differs** identifies unexpected or missing bindings. **Unverified** identifies missing evidence or readiness. **Matches target** describes settings only.
4. Expect `AITenant/models-as-a-service` to select only `pii` from `AIGuardrail/oss-checks` using `oss-nemo` in the default tenant. The demo selects Input for PII when API translation is on or unspecified, and Input and Output when it is explicitly off. Free adds no checks. Premium adds `prompt-injection` on Input only at its `llm/gpt-oss-20b` entry. Check both plans in **Settings → MaaS governance → Subscriptions**. A dashboard 503 requires separate service diagnostics before issuing new keys.

## Install or upgrade

1. Identify the intended server and operator. Inspect model references, tenant routing, built-in NeMo configuration and the current console plugins.

   ```bash
   oc whoami --show-server
   oc whoami
   unset PLAN_A PLAN_B
   bash scripts/lab.sh check
   oc get consoles.operator.openshift.io cluster -o jsonpath='{.spec.plugins}{"\n"}'
   ```

2. Use a trusted project. Console JavaScript is loaded into signed-in users' browsers. Restrict changes to the package, its ConfigMaps and its Service to trusted administrators. The tester can consume any mounted MaaS quotas. Review the named policy reads printed during preflight. Set `LAB_USER` for a different interactive username. Reapply previous `LAB_USER`, image and gateway overrides on upgrades. Omitting `LAB_USER` can reassign the managed tester to the installer.
3. For an authorized installation, run the following. This registers the cluster-scoped ConsolePlugin and appends only its name to the console operator list. Use `prepare` for a staged deployment without changing the enabled list, then `enable` to activate.

   ```bash
   bash scripts/plugin.sh install
   bash scripts/plugin.sh status
   ```

4. Check the ConfigMap version in `status` and compare its build hash with `/api/plugins/guardrail-lab/plugin-manifest.json` on the console origin after reconciliation. Reload the console tab. Open **Home → Guardrail Lab**, verify the single page title, **Live cluster** label and **Configuration** tab. Check that the layout fits with the console navigation expanded. Confirm that unauthorized users cannot access the lab API. The console proxy sends the signed-in user's bearer for a Kubernetes access review. Mounted keys stay on the server. Trust the console, its installed extensions, the proxy and the lab service before entering any credentials.
5. Open **Playground → Enter API keys** or use the open editor. Have the tester paste the matching keys, select **Check and use keys** and confirm **2 page keys**. If using an existing mounted pair, check **2 of 2 mounted** instead. Test **Safe prompt**, **Personal data** and **Prompt injection**. Each click sends the same prompt on A and B. Compare configured checks, HTTP status, response and timing in **Results**. A refusal is a completion. A generic denial alone does not demonstrate a policy block. Clear page keys after the demo. For a separate CLI check with mounted keys, use `bash scripts/lab.sh open` and run `bash scripts/smoke.sh gateway-verify` from a second terminal.
6. For an optional detector diagnostic, choose **Direct NeMo** explicitly and check `lab-nemo` is Ready. Compare PII alone with PII followed by prompt injection detection. This path skips MaaS and model inference. Switch back to **MaaS gateway** before demonstrating subscriptions.
7. Report the actual console URL, enrollment, readiness and test evidence. If there is no cluster connection, deliver the archive and clearly state what remains unverified. Exports contain prompts and response text.

## Remove or verify

- `bash scripts/plugin.sh disable` removes the name from the enabled list. `bash scripts/plugin.sh remove` also removes the registration and the plugin-specific resources while retaining the underlying lab. `bash scripts/lab.sh remove` removes the entire managed lab. Revoke issued keys separately.
- Test with Node.js 22 or later using `node --test scripts/test.js scripts/*.test.js`. Validate each shell script with `bash -n`. Rebuild the plugin after changing shared frontend sources. Replace all three generated files together in `assets/plugin-dist/` for a distributable package. Verify saved bundles and the active console independently.
