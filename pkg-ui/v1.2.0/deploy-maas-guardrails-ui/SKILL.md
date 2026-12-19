---
name: deploy-maas-guardrails-ui
description: Install or update Guardrail Lab as a native OpenShift web console dynamic plugin with a PatternFly 6 light layout on OpenShift 4.22 and OpenShift AI 3.6. Open in MaaS gateway mode and compare the same prompt on GPT-OSS-20B using two subscription API keys. Test PII and prompt injection, inspect policies, use Direct NeMo for optional diagnostics, troubleshoot access and remove the plugin safely. Also supports a standalone OpenShift Route or an offline preview.
---

# Guardrail Lab for the OpenShift web console

Run from the directory containing this file. Extract each release into a clean directory to keep old hashed JavaScript files out of the bundle. Follow [the operator guide](references/operator-guide.md) for access, validation, optional model switching and cleanup.

## Choose the deployment

- Prefer the native dynamic plugin for requests about the OpenShift web console. The navigation entry is **Home → Guardrail Lab** in the Administrator navigation. The direct path is `/guardrail-lab`. The OpenShift AI dashboard is a separate application.
- Version 1.2.0 uses the console’s PatternFly 6 theme tokens for the page header, tabs, test controls, comparison panels and history table. Verify it with the console in light mode. Leave the user’s theme and cluster branding unchanged. The offline preview uses light defaults and simulated data.
- The package includes compiled JavaScript, the SDK source, a lockfile and a server-side API. Fresh plugin installations use an internal HTTPS Service. They need no new Route, local Node.js, npm access or persistent port-forward.
- Use the existing cluster, default tenant `models-as-a-service`, and deployed `llm/gpt-oss-20b`. Never send UI traffic to rails-lab. Keep the tenant, external models and subscriptions unchanged. Check the guide for the separate capacity-switch procedure only when a lab shutdown or switchover is requested.
- For an explicitly standalone deployment, use `bash scripts/lab.sh deploy` before installing the plugin. Use `WITH_ROUTE=1 bash scripts/plugin.sh install` for both. Preserve a previous managed Route during upgrades. For an offline simulation, run `node assets/app/server.js --sample`.

## Compare through MaaS by default

- Default A is `gpt-oss-20b-free` and B is `gpt-oss-20b-premium`. Apply `PLAN_A` and `PLAN_B` overrides before check and install when the intended published plans differ. Confirm the two real subscriptions belong to the default tenant and target the existing ready model. Check which bindings actually differ. Plan names and two different keys alone cannot prove different enforcement.
- Use one existing subscription key per plan. Keep both in the managed `maas-guardrails-ui/guardrail-lab-keys` Secret. Never request credentials in chat, put them on the command line or send them to the browser. Keep valid, matching credentials on upgrades. When provisioning or rotating keys, have the operator run `bash scripts/keys.sh set` in an interactive terminal after installation. It prompts for both keys and restarts the pod. A blank, duplicate or malformed entry leaves the Secret unchanged.
- The live page starts with **MaaS gateway** selected. Loading or refreshing reads configuration only. On a click, both keys must discover the same ready model before either chat request. An incomplete pair keeps the comparison unavailable. Never substitute a diagnostic result or sample data for a gateway test.

## Install or upgrade

1. Identify the intended server and operator. Inspect model references, tenant routing, built-in NeMo configuration and the current console plugins.

   ```bash
   oc whoami --show-server
   oc whoami
   bash scripts/lab.sh check
   oc get consoles.operator.openshift.io cluster -o jsonpath='{.spec.plugins}{"\n"}'
   ```

2. Use a trusted project. Console JavaScript is loaded into signed-in users' browsers. Restrict changes to the package, its ConfigMaps and its Service to trusted administrators. The tester can consume mounted MaaS quotas. Set `LAB_USER` for a different interactive username. Reapply previous `LAB_USER`, `PLAN_A`, `PLAN_B`, image and gateway overrides on upgrades. Omitting `LAB_USER` can reassign the managed tester to the installer.
3. For an authorized installation, run the following. This registers the cluster-scoped ConsolePlugin and appends only its name to the console operator list. Use `prepare` for a staged deployment without changing the enabled list, then `enable` to activate.

   ```bash
   bash scripts/plugin.sh install
   bash scripts/plugin.sh status
   ```

4. Check the ConfigMap version in `status` and compare its build hash with `/api/plugins/guardrail-lab/plugin-manifest.json` on the console origin after reconciliation. Reload the console tab. Open **Home → Guardrail Lab**, verify the single page title, **Live cluster** label and **Configuration** tab. Check that the layout fits with the console navigation expanded. Confirm that unauthorized users cannot access the lab API. The console proxy sends the signed-in user's bearer for a Kubernetes access review. Credentials stay out of the page and its exports.
5. Check **MaaS gateway** is selected and both subscriptions are Active. Confirm the actual key assignments with the issuer. Use **Configuration** to verify the model and guardrail bindings. If either key is missing or stale, set the pair as above and refresh after rollout. Run **Safe prompt**, **Personal data** and **Prompt injection**. Each click sends the same prompt on A and B. Compare the declared checks, HTTP status, response and timing in **Results**. Review **Run history** and export the comparison if requested. A model refusal is a completion. A generic authorization denial is not evidence of a guardrail block.
6. For an optional detector diagnostic, choose **Direct NeMo** explicitly and check `lab-nemo` is Ready. Compare PII alone with PII followed by prompt injection detection. This path skips MaaS and model inference. Switch back to **MaaS gateway** before demonstrating subscriptions.
7. Report the actual console URL, enrollment, readiness and test evidence. If there is no cluster connection, deliver the archive and clearly state what remains unverified. Exports contain prompts and response text.

## Remove or verify

- `bash scripts/plugin.sh disable` removes the name from the enabled list. `bash scripts/plugin.sh remove` also removes the registration and the plugin-specific resources while retaining the underlying lab. `bash scripts/lab.sh remove` removes the entire managed lab. Revoke issued keys separately.
- Test with Node.js 22 or later using `node --test scripts/test.js scripts/*.test.js`. Validate each shell script with `bash -n`. Rebuild the plugin after changing shared frontend sources. Replace all three generated files together in `assets/plugin-dist/` for a distributable package. Verify saved bundles and the active console independently.
