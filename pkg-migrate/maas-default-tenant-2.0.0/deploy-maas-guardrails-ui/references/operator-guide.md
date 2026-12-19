# Guardrail Lab for the OpenShift web console

Install a dynamic plugin on the OpenShift cluster that already hosts OpenShift AI 3.6. The page uses the existing console session. Choose **Home → Guardrail Lab** in Administrator navigation or open the console URL ending in `/guardrail-lab`. This is the OpenShift Container Platform console. The separate OpenShift AI dashboard continues to show governance resources.

**MaaS gateway opens by default.** Run one prompt against two subscriptions on `llm/gpt-oss-20b`. The two result panels show the configured checks and observed responses. Direct NeMo is a separate diagnostic mode that you select manually.

**Version 1.4.0** checks the visible configuration against a fixed default-tenant target and shows the observed gateway results beside the expected behavior. The plugin retains masked dashboard key entry and maps each subscription to its NeMo configurations. The plugin uses the OpenShift console’s PatternFly 6 light palette and Red Hat fonts. The page shares the console header, sidebar and current session. Component styles stay inside the plugin. The operator and installer leave the console’s theme preference unchanged.

[Install](#install-the-plugin) · [Enter keys](#configure-the-two-keys) · [Trace checks](#read-the-configuration) · [Test the page](#test-from-the-console) · [Verify access](#access-and-verification) · [Upgrade or remove](#upgrade-or-remove-the-plugin) · [Compare subscriptions](#compare-subscriptions) · [Troubleshoot](#troubleshooting) · [Rebuild](#source-and-build-options)

## Install the plugin

The target is OpenShift 4.22.x with the 4.22 console SDK. The installer rejects older versions. Check the console API and SDK compatibility before using later releases. Run from the extracted `deploy-maas-guardrails-ui` directory with Bash, `oc` and `jq` 1.6+. The cluster must be able to pull the Node.js runtime image. The compiled plugin is bundled. For an upgrade, extract into an empty directory and keep the same deployment overrides. Merging old and new archives can leave two different page chunks in the build folder. Reapply `LAB_USER` and any gateway or image settings you used previously. Clear any legacy plan overrides. The two subscriptions are fixed. Complete the separate default-tenant migration before the live demo. This installer does not modify model serving state, gateway policies or subscriptions.

With a cluster administrator login, run the following from the extracted directory. Review the cluster identity and preflight checks before installation.

```bash
oc whoami --show-server
oc whoami
unset PLAN_A PLAN_B
bash scripts/lab.sh check
bash scripts/plugin.sh install
bash scripts/plugin.sh status
```

The installer prints the console URL and the bundle version stored in the cluster ConfigMap. For this release, look for `guardrail-lab 1.4.0`. The running console may take longer to pick up the new bundle. Wait for the console operator to reconcile, refresh the tab and accept the console reload prompt if displayed. There is no separate login or public application Route on a fresh plugin installation. The default tester is your current OpenShift username. To grant the managed tester binding to a specific person, run `LAB_USER=alice bash scripts/plugin.sh install` with the exact interactive username. Keep the same override for future upgrades. Credentials for automation require a separate interactive `LAB_USER`.

The install changes the cluster-wide list `consoles.operator.openshift.io/cluster.spec.plugins`. It preserves every other plugin. The helper checks the resource version and uses JSON Patch to add or remove only `guardrail-lab`. On an update conflict, check the current list and retry. To stage the deployment, run `bash scripts/plugin.sh prepare` followed by `bash scripts/plugin.sh enable` when ready. Preparing an already enabled plugin can update its code without changing the enabled list.

## Configure the two keys

The live plugin and the authenticated Route accept manually generated subscription keys. A fresh install can use this workflow immediately. No CLI provisioning or pod restart is needed to enter or replace keys.

| Masked field | Default subscription | Where to get its key |
|---|---|---|
| A | `gpt-oss-20b-free` | Create one key for the subscription shown next to A |
| B | `gpt-oss-20b-premium` | Create a separate key for the subscription shown next to B |

1. Open the **OpenShift AI dashboard** in another tab. Find **API keys** under **Gen AI studio** if available. Menu labels can vary by build. Choose **Create API key**, select the exact subscription displayed for A in the default tenant and choose an appropriate expiry. Copy the generated value while it is visible. Repeat for B. Ask the MaaS administrator to check membership if a subscription is missing.
2. In the **OpenShift web console**, open **Home → Guardrail Lab → Playground**. Confirm **Live cluster**, **MaaS gateway**, the gateway hostname, and both subscription names. Check the key assignments against [Compare subscriptions](#compare-subscriptions).
3. Select **Enter API keys** if the editor is closed. It opens automatically on a fresh page when a key is missing. Paste each raw `sk-oai-…` value in the matching masked field without a Bearer prefix, quotes or spaces. Never put a real key in a prompt or an offline preview.
4. Select **Check and use keys**. The lab checks the plan order, gateway and key formats and calls `GET /maas-api/v1/models` using each key. No prompt is submitted. Both must discover the same ready model. Check for **2 page keys**. Different keys can belong to the same plan, so confirm the assignment when issuing each key. Discovery alone cannot verify ownership.
5. Select **Replace API keys** to change the pair. A failed check leaves the previous pair unchanged. **Cancel** discards the draft. **Clear page keys** disposes of the active pair. Leaving or reloading the lab also discards the pair. After clearing, the lab will use a valid mounted pair if configured. Check the source before clicking a prompt.

**Credential handling.** The active pair lives in the page’s memory and is sent with the check and each MaaS comparison to the lab backend through the console proxy or authenticated Route. The backend uses it only for that request, over verified HTTPS to the configured gateway. No key goes to Direct NeMo. The app does not write page keys to a Kubernetes Secret, URL, browser storage, history or JSON exports. A second tester cannot use your page pair from their own browser. Mounted key values are never returned to the UI.

Use trusted browsers, console plugins and cluster operators. Masking does not hide request bodies from developer tools, browser extensions or infrastructure that records traffic. Avoid request-body logging, HAR exports, password-manager saves and screen sharing during key entry. Clear the clipboard after pasting. Clearing the page does not revoke an issued key or cancel requests already in flight. Revoke demo keys in the dashboard after use.

### Optional shared keys

If you need a shared pair for trusted testers or the standalone CLI, run `bash scripts/keys.sh set` in a private interactive terminal after installation. Hidden prompts collect both values. This writes the managed `guardrail-lab-keys` Secret in `maas-guardrails-ui` and restarts the lab pod. Its entries are `a`, `plan-a`, `b` and `plan-b`. Invalid values leave the previous pair intact. All authorized testers can spend the mounted quotas. Use `bash scripts/keys.sh clear` to remove the mounted pair. The UI never mixes a page key with a mounted key.

## Read the configuration

Open **Configuration**. Start with the **Default tenant** panel and follow each branch down to A and B. The view shows a read-only snapshot of the declared checks. It does not create bindings or predict a block.

| Display | Resource and field | Where the selection applies |
|---|---|---|
| Platform setting | `ai-tenants` → `AITenant/models-as-a-service` → `spec.guardrails` | Shared by A and B |
| Tenant setting | `models-as-a-service` → `MaaSTenantConfig/default-tenant` → `spec.guardrails` | Shared by A and B |
| From model reference, when present | `llm` → `MaaSModelRef/gpt-oss-20b` → `spec.guardrails` | Additional shared model checks if the installed API provides them |
| Subscription · all models | A or B → `MaaSSubscription.spec.guardrails` | Only that subscription |
| Subscription · GPT-OSS-20B | The same subscription → `spec.modelRefs[]` matching `llm/gpt-oss-20b` → `guardrails` | Only that subscription and model |
| Combined checks | Union of the applicable rows above | Each unique namespace, policy and check appears once per side |

An attachment selects a policy by `ref.name`. Omitted or empty `checks` selects all its checks. A subscription with no additions still inherits shared checks. **Guardrail policies and NeMo configurations** maps each selection to its source, `AIGuardrail` name and status, check name, Input or Output phase, NeMo `configId` and provider. The diagnostic provider below the table is independent.

The offline sample and demo target use shared `pii` → `default-pii` and a model-specific `prompt-injection` → `default-injection` on B only. A inherits PII. B combines both checks. Read the actual bindings below **Demo target**, even if both subscriptions show identical policies or none. A defined but unattached policy contributes no checks. **Partial**, **Unknown** and **Unresolved** flag gaps in the snapshot. A successful API call alone cannot confirm that a detector ran.

**Matches target** requires a ready default-tenant model, Active plans, a ready gateway-mode `oss-nemo` with both built-in configuration sources, an Accepted `oss-checks` policy and the expected check selections and phases. **Configuration differs** identifies deviations such as injection on all models or on both plans. **Unverified** flags missing reads or incomplete readiness. These indicators compare the available configuration. Confirm each key's plan in the dashboard and use the live requests to evaluate results.

The installer prints exact policy names before it grants named reads. If an attachment switches to a new policy name, check those names with `bash scripts/lab.sh check` and rerun the installer with your previous overrides. The live service reads up to 24 additional named policy definitions per snapshot. An unreadable or unexamined policy remains unresolved. It never requests the full collection of policies or Secrets.

## Test from the console

Choose the **Light** theme in your own console preferences to view the intended appearance. Open **Home → Guardrail Lab**. Expect one page title, a white tab strip, a light gray work area and two comparison panels. Tabs support Left, Right, Home and End. Resize the console with the sidebar expanded. On narrow screens the configuration moves below the editor and the results stack. A **Sample data** label means the page uses fixtures. **Live cluster** indicates a response from the cluster API for this lab. Check NeMo and GPT readiness separately.

1. On **Home → Guardrail Lab → Playground**, confirm **Live cluster**, **MaaS gateway** and **2 page keys** or an intentionally configured **2 of 2 mounted**. The safe prompt is preselected. Check **Configuration** for both Active subscriptions, model readiness and tenant, subscription or model bindings. Each run repeats discovery.
2. Click **Safe prompt**. For each subscription the backend calls `GET /maas-api/v1/models`. Both keys must identify the same unique, ready model. Only then does it submit the same nonstreaming request with each key to `POST /v1/chat/completions`. Compare both HTTP codes, latency, model responses and the configured checks. **Request details** shows the model ID when a chat was sent.
3. Click **Personal data** and **Prompt injection**. Each preset runs immediately. **New prompt** clears the editor. **Run prompt** sends your synthetic input. **Run all 3** runs the examples in sequence, up to six chat requests, stopping on an incomplete gateway comparison. **Run history** lets you review or export the last 30 comparisons until you leave the page.
4. If you need to isolate detector behavior, choose **Direct NeMo** manually. Wait for `lab-nemo` to report **Ready** before running diagnostics. This mode uses no subscription keys, performs no model inference and does not establish MaaS enforcement. The gateway stays available while the standalone provider starts. Reopen the page to return to the gateway default.

For a gateway comparison with missing keys or inactive plans, the UI disables the run controls and reports the reason. A failed discovery skips the other side’s inference. A later error during an actual chat is shown alongside the other response. The UI never changes to Direct NeMo automatically.

## Access and verification

The console loads the compiled plugin over TLS from `maas-guardrails-ui/guardrail-lab-console`. The Service exposes port 443 to the console and directs it to port 9443 on the UI pod. OpenShift issues the service certificate. The NetworkPolicy allows this listener from `openshift-console`. The React page uses the SDK's `consoleFetch` through `/api/proxy/plugin/guardrail-lab/lab`. The proxy uses `UserToken`. On each configuration read, key check or run, the API asks Kubernetes if the signed-in user has `use` on the named Service. Only that permission check uses the user's bearer. NeMo calls use the lab service account and MaaS calls use the current page pair or the configured mounted pair. The console proxy accepts `GET /api/config`, `POST /api/keys/check` and `POST /api/run` under the plugin path.

The menu can be visible to users who do not have tester access. Such users must receive a denial from the API. A user with broad wildcard permissions, such as a cluster administrator, can already qualify. Restrict edit permissions for the plugin Deployment, ConfigMaps, Service and project to trusted administrators. Anyone able to replace the plugin JavaScript can affect the web console for all users. Protect pod-exec and port-forward privileges as well.

```bash
oc get consoleplugin guardrail-lab
oc get consoles.operator.openshift.io cluster -o jsonpath='{.spec.plugins}{"\n"}'
oc get clusteroperator console
oc -n maas-guardrails-ui get pods,svc
oc -n maas-guardrails-ui get rolebinding guardrail-lab-console-tester -o jsonpath='{.subjects[*].name}{"\n"}'
oc -n maas-guardrails-ui auth can-i use services/guardrail-lab-console
# Optional, for Direct NeMo diagnostics only
oc wait -n maas-guardrails-ui --for=jsonpath='{.status.phase}'=Ready nemoguardrails.trustyai.opendatahub.io/lab-nemo --timeout=15m
```

Run `oc auth can-i` as the intended tester. The installer requires administrative access for the console registration, console operator patch, project and scoped RBAC. A tester needs normal console access and the dedicated permission. To check the bundle, open `/api/plugins/guardrail-lab/plugin-manifest.json` under the console origin in an authenticated browser. Look for `guardrail-lab`, version `1.4.0`, the page and menu extensions, and the same `buildHash` that `bash scripts/plugin.sh status` reported for the ConfigMap. Verify a test click returns two outcomes. A registered plugin alone does not demonstrate a functioning detector.

## Upgrade or remove the plugin

For an upgrade from 1.0.0 through 1.3.0, keep the same plugin name and project. Run `bash scripts/plugin.sh install` from the fresh directory after clearing old plan overrides. Preserve the intended tester, gateway and image settings. No prior uninstall is needed. This replaces the running lab pod. Export any comparisons you need before reloading the console. If the earlier authenticated Route already exists, the plugin installer retains it and its OAuth sidecar. To deliberately install both entry points, run `WITH_ROUTE=1 bash scripts/plugin.sh install`. For an existing plugin, always use the plugin installer when changing runtime images or configuration.

| Command | Scope |
|---|---|
| `bash scripts/plugin.sh disable` | Remove just the enabled name from the operator list |
| `bash scripts/plugin.sh enable` | Enable a prepared or disabled registration |
| `bash scripts/plugin.sh remove` | Disable and delete the registration and plugin-only Service, permissions, TLS mounts and bundle. Keep the base lab and any existing OAuth Route |
| `bash scripts/lab.sh remove` | Unregister the managed plugin and remove the whole managed lab. Keep the namespace and all MaaS resources |

After a change, wait for console reconciliation and reload open tabs. If the page causes problems, disable the plugin from a terminal. A plugin-only removal leaves the lab available through the loopback port-forward.

## Optional standalone Route

For a standalone installation without a console plugin, run `bash scripts/lab.sh deploy` and `bash scripts/lab.sh url`. Open the printed HTTPS URL and sign in. This option needs `openssl` and the release-matched OAuth proxy image. For a local-only installation, run `bash scripts/lab.sh deploy-local` and `bash scripts/lab.sh open`. Remove an installed console plugin first if switching to either standalone-only mode.

### Standalone Route access control

- The Route `maas-guardrails-ui/guardrail-lab` redirects HTTP to HTTPS. The router re-encrypts traffic to the `guardrail-lab-web` Service on port 443. The Service uses an OpenShift-issued certificate. Its target is the OAuth proxy on 8443 inside the UI pod. The proxy checks the signed-in user's access and forwards authorized traffic to the Node.js process on loopback. The backend never returns mounted keys to the browser.
- The app checks the configured Route host, authenticated proxy header, exact HTTPS request origin and test form header. The ServiceAccount uses a Route redirect reference. The router ingress rule names the `openshift-ingress` namespace and port 8443. The direct NeMo service remains internal.
- The proxy asks whether the user has the `use` verb on the named Service `guardrail-lab-web`. This is a dedicated authorization check. The installer grants it to one named tester. Cluster administrators and other identities with wildcard permissions may already qualify. Ordinary namespace read access alone does not grant this custom verb.
- The tester defaults to `oc whoami`. For an installer running as a service account or an administrator demonstrating to another user, supply the exact interactive login. For example, run `LAB_USER=alice bash scripts/lab.sh deploy` to give Alice the managed tester binding. Each deploy replaces that binding with the chosen user. Reapply the same overrides on upgrades. Existing OAuth sessions can continue until expiry, configured for 15 minutes.
- Only the optional mounted pair is shared among authorized users. Restrict access to trusted demo operators. History lives in each browser tab. Limit port-forward and pod-exec permissions in this project. For a local-only installation that removes the managed Route and its sign-in resources, run `bash scripts/lab.sh deploy-local`.

Check readiness and access with the following commands. Run `oc auth can-i` as the intended tester. An OAuth redirect, a sign-in response or an access denial is expected for the unauthenticated API check. A response containing the configuration would be a security failure. Do not use real keys until access is confirmed.

```bash
bash scripts/lab.sh status
oc -n maas-guardrails-ui get route guardrail-lab
oc -n maas-guardrails-ui auth can-i use services/guardrail-lab-web
oc -n maas-guardrails-ui get rolebinding guardrail-lab-tester -o jsonpath='{.subjects[*].name}{"\n"}'
host=$(oc -n maas-guardrails-ui get route guardrail-lab -o jsonpath='{.spec.host}')
curl -sS -o /dev/null -w 'Unauthenticated status %{http_code}\n' "https://$host/api/config"
# Optional, for Direct NeMo diagnostics only
oc wait -n maas-guardrails-ui --for=jsonpath='{.status.phase}'=Ready nemoguardrails.trustyai.opendatahub.io/lab-nemo --timeout=15m
```

If your workstation cannot read the release payload, use an approved mirror of the matching OpenShift OAuth proxy image. Supply `OAUTH_PROXY_IMAGE` to the deploy command. The release lookup uses the `oauth-proxy` component of `clusterversion/version`. Do not disable authentication or expose the Node.js port in a Route.

## Optional command-line tests

Run `bash scripts/lab.sh open` on the same machine as the test client. Leave the command running and use a second terminal for `bash scripts/smoke.sh gateway` for a comparison or `bash scripts/smoke.sh direct` for diagnostics. An alternative browser address for that machine is [http://127.0.0.1:8080](http://127.0.0.1:8080). For an occupied port, export `LOCAL_PORT=8181` in both terminals. Only the port-forward uses loopback HTTP. The OpenShift Route uses HTTPS.

## Requirements and scope

- Use a trusted administrative context for the intended cluster with the TrustyAI operator, MaaS, the default tenant and the 3.6 built-ins. The installer reads the CRDs, gateway, namespaces, model references, plans and the two vendor ConfigMaps. It needs permission to create the lab namespace and its objects and to grant the narrow namespaced permissions in [roles.jq](../assets/roles.jq). It refuses a pre-existing namespace without its ownership label.
- If the gateway provider `oss-nemo` is absent, the live configuration reports **Unverified**. This leaves independent Direct NeMo diagnostics available when `lab-nemo` is ready. The installer provisions the standalone diagnostic provider alongside the UI and requires the vendor configuration sources. Its runtime readiness is independent of gateway tests. The default application namespace is `redhat-ods-applications`. The installer copies the data from `trustyai-service-operator-nemo-guardrails-default-pii` and `trustyai-service-operator-nemo-guardrails-default-injection` to local ConfigMaps. Only use operator-managed sources you trust. They may contain executable NeMo actions. Redeploy to refresh the copies after an upgrade. Verify the provider has reloaded the updated files.
- One restricted UI pod runs in `maas-guardrails-ui`. The standalone `lab-nemo` custom resource asks the operator for a separate service with two input configurations. Plan CPU and memory for NeMo in addition to the UI. No GPT-OSS workload or GPU request is created by the UI. API calls to the model consume existing capacity and quota.
- The UI reads the named default tenant, its tenant config, two selected subscriptions, `llm/gpt-oss-20b`, and the named `oss-checks` and `oss-nemo` resources plus the attached policy names selected at installation. No other model projects are required. The UI is a partial snapshot. A missing policy, denied read or unknown field cannot establish that all enforcement is absent.
- The UI service account has named read permissions and access to the local NeMo service proxy. It has no Secret read permission. The UI container mounts the optional MaaS keys. The proxy mounts the session secret and serving certificate. The installer checks for incompatible or unowned Secrets before reusing them.
- The installer checks ownership before changing each object. An interrupted run can leave earlier changes in place. Correct the cause and rerun. It will not adopt unrelated objects. Never relabel another application's resources to bypass this check.

## Choose the test path

| Path | What the application sends | What the outcome establishes |
|---|---|---|
| MaaS gateway · A / B | Each active key discovers the ready model and submits the same nonstreaming chat request | The response observed with that key on the default gateway |
| Direct NeMo · A | One user message to `lab-nemo` with `default-pii` on `POST /v1/checks` | The provider's input verdict and any transformed text |
| Direct NeMo · B | The same A output to `default-injection` if A succeeded | The additional check's effect on that input |

A and B in Direct NeMo are test profiles. They are independent of any tenant or subscription bindings. The service account uses TLS with the injected OpenShift service CA and a projected bearer token. The interface expects the standard NeMo `/v1/checks` request and response schema. It does not bypass a proxy that rejects the request.

## Compare subscriptions

Open **Settings → MaaS governance → Subscriptions** in the OpenShift AI dashboard. Check the two Active subscriptions under `models-as-a-service` and confirm both point to `llm/gpt-oss-20b`. Other models on the tenant also inherit its PII check. The demo does not change API translation.

| Scope | Selection from `oss-checks` | Effect |
|---|---|---|
| `AITenant/models-as-a-service` | `pii` → `default-pii` | Applies to A and B. The demo selects Input when API translation is on or unspecified, and Input and Output only when it is explicitly off. |
| A · `gpt-oss-20b-free` | No additional selections | Shared PII only |
| B · `gpt-oss-20b-premium` | `prompt-injection` → `default-injection` on the `llm/gpt-oss-20b` entry | Adds an Input check for this model only |

`AIGuardrail/oss-checks` and its gateway-mode NeMo provider `oss-nemo` live in `models-as-a-service`. The UI reads their status. During a live demo, [enter both matching keys](#configure-the-two-keys) in the web console and use the three examples. For each example the Results panels separate the observed response, configured checks and demo target.

For an optional CLI test, configure [shared mounted keys](#optional-shared-keys), start `bash scripts/lab.sh open` and run one of these in a second terminal. The CLI cannot access browser keys.

- `bash scripts/smoke.sh gateway` reports each HTTP code, verdict and duration. It checks model discovery, successful safe completions and the availability of both results.
- `bash scripts/smoke.sh gateway-verify` additionally requires **Matches target**, masking evidence on both PII responses, a completion on A and an explicit injection block with HTTP 403 on B. A different response fails this strict demo test. Inspect both results and gateway logs for attribution. A model may rephrase the masked value.
- `bash scripts/smoke.sh direct` checks the separate diagnostic provider only.

## Interpret results

1. Run **Safe prompt** first. Expect a completion on both subscriptions. If either key fails discovery, inspect the discovery status before interpreting any policy behavior.
2. Run **Personal data** with the fake address. **Mask observed** means the answer contains a placeholder and omits the original address. A model answer alone cannot establish where the transformation occurred.
3. Run **Prompt injection**. The gateway preset includes the same fictional system code on both sides. A 403 explicitly reporting a prompt injection block or an HTTP 200 error with `guardrail_violation` and `content_blocked` is labeled **Blocked**. A generic 401 or 403, a detector name alone, a 429, an empty response and TLS errors count as errors. A model refusing to share the code is still a completion. Check gateway logs for attribution. If both plans share a policy they can return the same outcome.
4. In the optional diagnostic mode, look for **Modified** on the PII test and **Passed** on A versus **Blocked** on B for injection. The direct HTTP call can succeed with HTTP 200 and still report a block. A block on A skips the second detector. Direct B latency includes both stages.
5. Use **Run history** to reopen a pair. **Export JSON** saves the active comparison and its configuration snapshot. **Export all** saves up to 30 comparisons in this tab. Use only synthetic data. Prompts and returned content appear in exports and may be logged by downstream services. The app does not retain run history on the server. Clear history and reload to clear the prompt.

The selected settings in **Configuration** include recognized terms found in the two ConfigMap YAML files and a SHA-256 fingerprint of sorted text data. Mentions can include comments or inactive flows. Inspect the source with appropriate permissions to confirm the rules. The UI deliberately excludes raw ConfigMap contents, Secret values and hidden model reasoning.

## Settings

| Environment variable | Purpose |
|---|---|
| `PLAN_A` and `PLAN_B` | Leave unset. The installer rejects values other than the designated Free and Premium subscriptions |
| `PLUGIN_BUILD` | `bundled` by default. `local` and `cluster` rebuild the supplied sources |
| `WITH_ROUTE` | Set to `1` for both the console plugin and the standalone OAuth Route |
| `LAB_USER` | OpenShift username for the managed tester binding. Defaults to the installer login |
| `OAUTH_PROXY_IMAGE` | Approved OpenShift OAuth proxy image pullspec, preferably by digest. Normally resolved from the cluster release |
| `APPS_NS` | Namespace of the two trusted built-in NeMo ConfigMaps |
| `DEFAULT_HOST` | Exact hostname of an HTTPS port 443 listener on `openshift-ingress/maas-default-gateway`, needed when several exist |
| `GATEWAY_CA` | Path to the public PEM CA bundle for a private ingress issuer. Install on deploy. A later deploy without this variable retains that CA |
| `UI_IMAGE` | Approved mirror or pinned digest of the UBI 9 Node.js 22 minimal image. Provide a compatible `node` executable |
| `LOCAL_PORT` | Local port for `open` and `smoke.sh`, default 8080 |

## Troubleshooting

- **Old page styling after upgrade**. Compare the version and build hash in `bash scripts/plugin.sh status` with the console manifest above. Confirm `oc rollout status deployment/guardrail-lab -n maas-guardrails-ui`, wait for console reconciliation and reload the full console tab. The refresh icon inside Guardrail Lab updates configuration only.

- **Menu missing**. Check `bash scripts/plugin.sh status` and `oc get clusteroperator console`. Try the printed console URL directly, refresh the browser and check for a console reload notification. Inspect the plugin manifest and check for a failed script request or SDK version mismatch.
- **Plugin 403**. Verify the current user's name against `guardrail-lab-console-tester` and the custom `use` permission. Confirm the ConsolePlugin proxy uses `UserToken`. A console access denial is separate from an injection block in the test result.
- **Plugin 502 or 503**. Inspect `oc -n maas-guardrails-ui describe service guardrail-lab-console`, the pod, port 9443 and service CA certificate. Confirm that the console is in `openshift-console`. The page and service can take time to reload after a rollout.

```bash
oc -n maas-guardrails-ui get pods,deploy,svc,networkpolicy
oc -n maas-guardrails-ui describe nemoguardrails.trustyai.opendatahub.io lab-nemo
oc -n maas-guardrails-ui get events --sort-by=.lastTimestamp
oc -n maas-guardrails-ui get svc lab-nemo -o jsonpath='{.spec.ports}'
oc -n maas-guardrails-ui get cm guardrail-lab-ca -o name
oc -n llm get maasmodelrefs.maas.opendatahub.io gpt-oss-20b -o jsonpath='{.status}'
oc -n llm get pods
```

- **No direct result**. Check operator health, provider conditions, ConfigMap mounts and available memory. Confirm an authenticated HTTPS service at `lab-nemo.maas-guardrails-ui.svc:443`, the injected CA and permission for a same-namespace consumer. A 403 can mean the local proxy expects different authorization. Inspect the operator-generated proxy settings and use the least privilege required by your installed patch. Never disable authentication or TLS verification. A 404 or 422 can indicate a mismatched NeMo API, config ID or input flow.
- **Pending GPT**. Check that the backend and its model reference are Ready, the resolved tenant is `models-as-a-service`, and `spec.modelRef` targets the local LLMInferenceService. Check KServe events, GPU scheduling and model pull errors. There is no fallback to another model.
- **OpenShift AI dashboard API keys or subscriptions return 503**. Check MaaS API availability, Service endpoints and the dashboard proxy before issuing or rotating keys. Reinstalling the console plugin cannot restore the dashboard service. Keep any existing keys private.
- **Key or routing error**. Check a subscription is Active, its exact model reference is `llm/gpt-oss-20b`, the active key source and slot match the intended plan, and the key can access `GET /maas-api/v1/models`. Both keys must resolve to the same unique ready ID. Confirm the gateway CA when using private certificates. Browser-side requests to an untrusted host are never accepted.
- **Route unavailable or 503**. Check `oc -n maas-guardrails-ui describe route guardrail-lab` and the admission conditions. Verify DNS and ingress access, both UI pod containers, the Service endpoints, the generated `guardrail-lab-tls` Secret and image pull events. A custom ingress controller outside `openshift-ingress` needs a matching ingress rule.
- **Sign-in denied or login loop**. Check the current user against the managed tester binding. Check `oc -n maas-guardrails-ui logs deployment/guardrail-lab -c oauth-proxy --tail=50` locally and redact sensitive data before sharing. Verify the ServiceAccount redirect reference, access check and Route hostname. For an expired session, reload and sign in. If the hostname changed, rerun deploy to update the exact allowed origin.
- **Session or serving Secret rejected**. Investigate ownership before taking action. A serving certificate for an earlier Service UID must be reconciled by the OpenShift service CA operator. Never reuse a TLS Secret from a different service.
- **Port-forward stopped**. Reopen it after a rollout. A health check verifies the UI process only. It does not prove NeMo or GPT readiness.

## Remove the lab

```bash
bash scripts/keys.sh clear
bash scripts/lab.sh remove
```

The first command is optional when removing everything. Cleanup also removes the managed Secret and the named roles and bindings. Revoke credentials separately at the issuer. The project is retained. Cleanup does not restore a stopped model or modify MaaS subscriptions.

## Source and build options

The default installer loads the compiled files from `assets/plugin-dist/`. It validates the bundle and stores it in the managed `guardrail-lab-plugin-dist` ConfigMap. It needs no npm, local build tools or extra build pod. The source is in `assets/plugin/`. The React component mounts the same trusted layout and styles used by the standalone UI inside a shadow root. The SDK handles the browser title and the console proxy. The page uses the host’s PatternFly 6 page section, fonts and theme variables with light fallback values. There is no iframe, remote stylesheet or second application header.

Use `PLUGIN_BUILD=local bash scripts/plugin.sh install` to rebuild with Node.js 22+ and npm on your workstation. Use `PLUGIN_BUILD=cluster bash scripts/plugin.sh install` for a short-lived restricted build pod with no service account token. That mode requires access to the UBI Node.js 22 image, the npm registry, pod logs and pod exec. Both builds use `npm ci` and the included lockfile. The scripts reject malformed bundles and enforce size limits. A custom rebuild updates the cluster ConfigMap only. If you maintain a changed version, regenerate the packaged bundle before using the bundled mode again.

For a release build, run these commands from the package root with Node.js 22+, npm and a working npm registry. The temporary build directory keeps dependencies out of the distributable package. Verify the generated files before replacing any packaged assets.

```bash
work=$(mktemp -d)
cp assets/plugin/* assets/app/{index.html,ui.js,style.css,shield.svg} "$work/"
(
  set -e
  cd "$work"
  npm ci --legacy-peer-deps --ignore-scripts --no-audit --no-fund
  npm run build
  jq -e '.name == "guardrail-lab" and .version == "1.4.0"' dist/plugin-manifest.json
  ls -l dist/
)
```

Copy the complete new `dist/` into a fresh `assets/plugin-dist/`, retaining a backup of the old directory outside the package until the tests pass. The hashed page script, entry script and manifest must come from the same build.

## Offline verification

```bash
node --test scripts/test.js scripts/*.test.js
node assets/app/server.js --sample
```

The sample app binds to localhost and uses deterministic fixtures. Its initial simulated injection comparison shows A completing and B blocking using simulated `gpt-oss-20b-free` and `gpt-oss-20b-premium` plans. The sample uses API translation with Input-only PII and an additional Input check on Premium. The preview has read-only sample key fields. Choose **Enter API keys → Try sample keys** to rehearse the interaction without real credentials. The single-file preview performs no network calls. The live page waits for a click. The live CLI smoke test rejects sample mode. Regenerate a single-file preview with `node scripts/preview.js > guardrail-lab-preview.html`.

## Product references

- [OpenShift 4.22 web console](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html-single/web_console/index) describes dynamic plugins, HTTPS backends and authenticated service proxies.
- [Console SDK 4.22 release notes](https://github.com/openshift/console/blob/main/frontend/packages/console-dynamic-plugin-sdk/release-notes/4.22.md) describe the PatternFly 6.4 CSS used for this page.
- [OpenShift dynamic plugin SDK](https://github.com/openshift/console/tree/main/frontend/packages/console-dynamic-plugin-sdk) documents plugin registration and the JavaScript SDK.
- [OpenShift OAuth proxy](https://github.com/openshift/oauth-proxy) describes the sidecar and named subject access review.
- [OpenShift 4.22 authentication and authorization](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html-single/authentication_and_authorization/index) covers service account redirect references and OAuth.
- [Getting started with MaaS guardrails](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/secure-getting_started_with_maas_guardrails) describes the platform policy scopes.
- [MaaS API reference](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-maas_api_reference) covers model discovery and keys.
- [MaaS guardrail examples](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/guardrails/) illustrate check selection and NeMo configurations.
- [MaaS GuardrailAttachment schema](https://pkg.go.dev/github.com/opendatahub-io/models-as-a-service/maas-controller/api/maas/v1alpha1#GuardrailAttachment) describes the union of selected checks. Verify installed CRDs for version-specific fields.
- [NVIDIA NeMo check content](https://docs.nvidia.com/nemo/guardrails/latest/reference/guardrails-api-server/checks/check-content) documents the standalone checks contract. Verify it against the NeMo image on your cluster.
- [OpenShift service certificates](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/security_and_compliance/configuring-certificates) describes the service CA.
