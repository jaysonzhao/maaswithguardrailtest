# OpenShift AI 3.6 · Recover the LLM Utilization page

Use this when **Observe & monitor → Metrics → LLM Utilization** shows **Bad Request** across GPU, running requests, waiting requests and other panels, even for one model. A page-wide failure makes shared request handling the first thing to test. The screen text alone does not identify the failing service or establish an HTTP status.

[Start](#start) · [Browser evidence](#browser-evidence) · [Choose a fix](#choose-a-fix) · [Backend check](#backend-check) · [Repair](#repair) · [Rollback](#rollback) · [Verify](#verify) · [Sources](#sources)

## Start

Run from the extracted `rhoai-llm-utilization` directory on a macOS or Linux workstation or bastion with Python 3.9+ and a logged-in `oc`. No pip packages, model API keys, or cluster installs are needed. Use a kubeconfig you trust. Confirm the intended cluster first.

```bash
oc config current-context
oc whoami --show-server
oc whoami
umask 077
python3 -B scripts/utilization.py check --out inventory
```

Read `inventory/report.json`. The check uses the DSCI monitoring namespace when available. It falls back to `redhat-ods-monitoring`. Set `--namespace` if yours differs. The summary contains names and fingerprints, so review it before sharing. No raw datasource definitions, expanded queries, log lines or sample values are included. Use a new output folder on each run. Exit 0 means the inventory completed without flagged items. Exit 2 means review the findings. Exit 1 means a command or input failed. An inventory cannot confirm that a chart works.

For deeper local inspection, reproduce the error and run the following within 15 minutes. Replace the namespace with the detected one. Omit `--logs` if component logs are restricted. The optional scan reads bounded logs from a sample of matching Perses or restricted proxy deployments and prints counts only. The counts can include unrelated traffic. `--queries` writes private templates to `details/queries.local.json`. Keep this file local.

```bash
MON=redhat-ods-monitoring
python3 -B scripts/utilization.py check --namespace "$MON" --logs --queries --out details
oc get persesdashboards.perses.dev -n "$MON"
oc get persesdatasources.perses.dev -n "$MON"
oc get pods -n "$MON"
oc get csv -A -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,PHASE:.status.phase' | grep -Ei 'rhods|rhoai|observability|perses'
```

The last command is optional and requires cross-namespace CSV listing. For a failed inventory, check `oc api-resources --api-group=perses.dev` and `oc auth can-i list persesdashboards.perses.dev -n "$MON"`. Ask an authorized monitoring administrator for the missing check. A permission error does not establish that a resource is absent.

Read the comparison for the tab actually served to your user. A name ending in `-admin` may select a different definition. Compare project and model variable names and the resolved **Prometheus** source. Different fingerprints can reflect legitimate per-tab metric selectors. A missing named source or ambiguous default can require checking global resources or how the dashboard backend supplies its defaults. Do not create a datasource based on the inventory alone.

## Browser evidence

1. Keep the same user, **Last 30 minutes**, and one Ready GPU deployment, for example `llm / gpt-oss-20b` if currently Ready. An All-only filter problem cannot explain a failure already reproduced here. Do the comparison before changing the cluster.
2. Open browser Developer Tools → Network → Fetch/XHR. Enable Preserve log, clear the list and refresh the tab. Inspect the **first failed request**. Look for `query_range`, `query`, variable values, the Perses proxy, or a dashboard configuration request. If there are no failed queries, inspect the first failed configuration/variable request or client exception. Do not fabricate a Prometheus response.
3. Record HTTP status, the service/path **without the host or query string**, a short sanitized response reason and UTC time. For range requests compare decoded `query`, `start`, `end`, `step` and the presence of separate namespace parameters. Inspect the Payload tab for POST. Check for an unresolved variable, empty matcher, double encoding or an invalid regex. Look at two different families, such as GPU and requests waiting.
4. Open **LLM Traffic** and **LLM Performance** in the same session with the same selections. Capture one successful request if available. A successful tab using a different datasource is a weaker control. Compare the actual browser requests with the private templates. A proxy can append a namespace after the browser sends the request.
5. Retest in a private window with the same identity. If a fresh session works, sign out and back in, clear only this site's stale data if needed and verify a hard reload. If the problem recurs across sessions, continue below.

**Optional offline comparison.** The following fictional example illustrates a zero step. It is not a diagnosis of your cluster. Copy only sanitized fields into a private file named `evidence.json`. Replace the sample rows with actual evidence. Use `query` for instant requests and `query_range` for range requests. Omit unavailable fields. The checker flags incomplete evidence and never contacts the cluster. Do not paste a HAR, request URL, Copy as cURL, credentials, cookies, or tokens. Do not share the private input file.

```json
[
  {"panel":"GPU utilization","endpoint":"query_range","status":400,"start":1800000000,"end":1800001800,"step":0,"query":"accelerator_gpu_utilization","namespace":"demo","errorType":"bad_data","error":"zero or negative query resolution step"},
  {"panel":"Requests waiting","endpoint":"query_range","status":400,"start":1800000000,"end":1800001800,"step":0,"query":"kserve_vllm:num_requests_waiting","namespace":"demo","errorType":"bad_data","error":"zero or negative query resolution step"},
  {"panel":"LLM Traffic","endpoint":"query_range","status":200,"start":1800000000,"end":1800001800,"step":"60s","query":"sum(up)","namespace":"demo"}
]
```

```bash
python3 -B scripts/requests_check.py evidence.json
```

Exit 0 means complete HTTP 200 rows with no flagged issues. Exit 2 indicates failures or incomplete parameters. Exit 1 means the evidence was rejected. Use distinct panel names. The tool compares a single namespace string per row. If the proxy sends repeated namespace parameters, verify those separately in Network. HTTP 200 may still carry an empty result or a wrapped error.

## Choose a fix

| Evidence | What to do next |
|---|---|
| All three LLM tabs return the same error from the same route | Investigate the shared dashboard service, datasource, proxy and the installed build combination. Check monitoring pod readiness, conditions, version skew and the first upstream error. Restore the last supported source configuration or complete the supported operator update when drift is proven. |
| Utilization alone fails, peers work | Compare the actual board variant, shared filters, resolved source, selectors and interval expansion. Check the first failing variable request before editing individual panels. A broken common variable can affect every query. |
| HTTP 400 mentioning a missing query, invalid time or invalid resolution | A range query needs a decoded expression, ordered start and end, and a positive step. Retest with a shorter preset window and the loopback test at 60 seconds. Correct the request builder or supported dashboard version if the UI generates malformed parameters. Do not hard-code a chart query to fix a bad step. |
| Parser reports an unexpected token, bad regex or unresolved variable | Compare the expanded expression with its exact panel field and the installed variable names. Restore the trusted matching template or affected existing variable setting using the procedure below. If the template is correct but expansion is wrong, reconcile the frontend and plugin versions. |
| Proxy explicitly requires a namespace | Verify the proxy expects project scoping and that the selected project is authorized. Compare the actual datasource configuration and namespace variable with the same build's supported source. Restore them through their owner. Never substitute an unrestricted datasource. |
| HTTP 401 or 403 | Renew the dashboard session. Recheck the same user's access to the project and metrics with the administrator. Avoid blanket role grants. |
| HTTP 422 with duplicate series or many-to-many | Inspect the reported matching labels, both sides of the join and duplicate scrape targets. Restore label uniqueness at the source or the supported join expression. Blind summation can double-count utilization. |
| HTTP 429, timeout, or 5xx | Compare shorter ranges and a single model, then inspect proxy, endpoint health, limits and resource pressure. Do not edit PromQL based only on the HTTP code. |
| Successful response with no samples | Verify active replicas, traffic, scrape targets, accelerator exporter and vLLM recording rules. Check both raw and normalized names in the installed build. A missing DCGM series does not explain HTTP rejections for waiting requests. |

**Project scoping.** Upstream scoped Perses examples use `queryParams.namespace` with `${namespace:queryparam}` and a `namespace` list variable. All expands to concrete authorized projects. If this exact design is installed, a wildcard All setting or duplicating a namespace matcher can cause problems. A wildcard alone is a poor explanation when the single-model case fails too. Preserve `exported_namespace` and all tenancy enforcement. Confirm actual scope at the proxy before making changes. These are upstream patterns, not a universal 3.6 patch.

**Managed resources.** Look at the owner references, labels and field managers of the specific resource locally. Absence of an owner reference does not prove it is unmanaged. For managed resources, restore the approved configuration at its source and allow reconciliation. If a stock definition from the installed build is defective, provide Red Hat Support with the build numbers, affected role, UTC time, reviewed inventory, sanitized error and one contrasting request. Avoid repeatedly patching a generated resource, restarting GPU workloads, changing MaaS subscriptions or changing Loki configuration.

## Backend check

Optional for monitoring administrators with permission to query the **same** Prometheus backend. This can see metrics beyond a single project. Confirm that access is authorized. A local backend test cannot prove the dashboard's permission or proxy path. Skip this if the source is different or the backend requires a different authenticated path. Do not weaken TLS or grant permissions to run a probe.

In terminal A, use the monitoring namespace and choose the Ready pod the datasource actually uses. Replace `POD_NAME`. If the selector returns nothing, identify the live workload before proceeding.

```bash
MON=redhat-ods-monitoring
oc -n "$MON" get pods -l prometheus=data-science-monitoringstack
oc -n "$MON" port-forward --address 127.0.0.1 pod/POD_NAME 19090:9090
```

In terminal B, from the kit directory, start with a short control, then use the decoded **expanded** query from a failed panel. Keep each expression in a separate file with no surrounding JSON, URL or credentials. Use the same model scope as the failed request. The range ends at the current time, so this normalizes parameters rather than replaying the original timestamps.

```bash
umask 077
printf '%s\n' 'vector(1)' > control.promql
python3 -B scripts/prom.py --port 19090 --query-file control.promql
python3 -B scripts/prom.py --port 19090 --minutes 30 --step 60 --query-file gpu.promql
python3 -B scripts/prom.py --port 19090 --minutes 30 --step 60 --query-file waiting.promql
```

Stop the forward with **Ctrl+C** when finished. If the same decoded queries work here, compare request serialization, proxy scoping, endpoint and session. A difference in endpoint, scope, timing or step can also explain the result. A parser error here points to the expanded query. If the control fails, fix or verify the forward before interpreting other tests.

To check candidate metric names, an administrator may also run `python3 -B scripts/prom.py --port 19090 --minutes 5` while the forward is active. It checks three candidate GPU names and three vLLM names across the backend, returns counts only and limits response size. Skip this broad test on large installations. Prefer a scoped query from the actual panel. Exit 2 on incomplete baseline coverage is a prompt to check installed names. Zero-valued samples still count as data.

## Repair

Use only for **confirmed drift** in existing Prometheus query strings or existing project/model list flags and defaults on a specific Utilization dashboard. The script never selects a replacement from a peer automatically. It cannot repair the UI request builder, add missing variables, rewrite datasource references, fix a broken proxy or change RBAC. Those fixes belong with the appropriate owner. An accepted Kubernetes patch does not validate PromQL syntax.

Inventory can recognize custom board names. Export and repair accept only names beginning with `dashboard-`. For a nonstandard name, empty query, unsupported template or unrecognized variable type, restore the trusted source through its owner. Do not rename the dashboard to bypass the check.

1. Identify the exact active resource from the inventory and browser. Verify the intended server independently and replace the three values below. Use an authorized change window for a shared dashboard. Prefer the owning source for managed objects.
2. Export the narrow editable fields. The **candidate** contains potentially private PromQL. Keep the original, candidate and recovery files local. Use new filenames for each run.

```bash
umask 077
MON=redhat-ods-monitoring
BOARD='REPLACE_WITH_EXACT_DASHBOARD_NAME'
SERVER='https://api.REPLACE_WITH_CLUSTER_DOMAIN:6443'
python3 -B scripts/utilization.py export --namespace "$MON" --dashboard "$BOARD" --file before.json
cp -i before.json candidate.json
```

3. Edit only incorrect values under `fields` in `candidate.json`. Recover them from a trusted definition for the same release, dashboard variant and datasource or a verified correction. For example, if a panel references a misspelled model variable and the known-good expression and expanded query verify the correction, change that expression alone. Preserve scope, label names and all unrelated fields. Do not change paths or metadata. Test the expanded correction against the authorized backend when possible.
4. Review the local diff and run a server-side preview. `diff` returns 1 for differences. The preview requires patch permission. It tests the live identity, spec fingerprint, resource version and original values. It does not persist a change.

```bash
diff -u before.json candidate.json
python3 -B scripts/utilization.py repair --namespace "$MON" --dashboard "$BOARD" \
  --server "$SERVER" --file candidate.json
```

5. Only after reviewing the changes, supply the printed plan code. This runs the dry run again, writes an exclusive private undo file and patches just the changed paths. If the target drifted or the operation was interrupted, inspect the live resource first. Never force an old plan.

```bash
python3 -B scripts/utilization.py repair --namespace "$MON" --dashboard "$BOARD" \
  --server "$SERVER" --file candidate.json --apply --confirm REVIEWED_PLAN_CODE --backup undo.json
```

## Rollback

For a regression, preview the matching `undo.json`, inspect the differences and use its **new** code. The undo requires the exact post-change spec and UID. If the operator already reconciled or someone else made changes, compare the live source again. Do not force a rollback. For owner-level changes, revert through that same owner.

```bash
python3 -B scripts/utilization.py rollback --namespace "$MON" --dashboard "$BOARD" \
  --server "$SERVER" --file undo.json
python3 -B scripts/utilization.py rollback --namespace "$MON" --dashboard "$BOARD" \
  --server "$SERVER" --file undo.json --apply --confirm REVIEWED_ROLLBACK_CODE --backup redo.json
```

## Verify

- Rerun `python3 -B scripts/utilization.py check --namespace "$MON" --out after` after reconciliation. Confirm the intended variant and changed fields remain.
- Refresh **Last 30 minutes** with the original single model, then **All**. Check every panel, including GPU, running, waiting, KV cache and any CPU, memory or detail panels present. Confirm the requests succeeded and there are no wrapped errors.
- Under normal known traffic, confirm samples exist for the expected metrics. Waiting requests may legitimately be zero. If HTTP failures are resolved and one chart is empty, track the remaining telemetry gap separately.
- Verify LLM Traffic and LLM Performance still work for the same user and project scope. A healthy API response alone is insufficient for declaring recovery.

## Sources

Use the installed 3.6 manifests and the actual response as the authority for this cluster. The earlier Red Hat guide and upstream implementation describe useful checks. Metric names and resource shapes may vary.

- [Red Hat OpenShift AI 3.6 documentation](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6) and [Red Hat monitoring reference for llm-d](https://access.redhat.com/kb/7149157)
- [Red Hat OpenShift AI 3.5 monitoring and chart reference](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/html/deploy_models_using_distributed_inference_with_llm-d/monitoring-llmd-deployments) and [administrator observability guide](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/html/managing_openshift_ai/managing-observability_managing-rhoai)
- [Open Data Hub dashboard integration](https://github.com/opendatahub-io/odh-dashboard/blob/main/docs/observability.md) and [Perses operator resources](https://perses.dev/docs/operator/latest/user-guide/)
- [Prometheus HTTP API and response codes](https://prometheus.io/docs/prometheus/latest/querying/api/) and [Prometheus label proxy](https://github.com/prometheus-community/prom-label-proxy/blob/main/README.md)
