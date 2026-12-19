# Repair the OpenShift AI 3.6 MaaS Usage dashboard

**Symptom** — Observe & monitor → Metrics → Usage opens, but several cards report `No datasource found for kind 'LokiDatasource' and name 'usage-logs-all'`.

The dashboard failed to resolve its datasource. An empty time window is a different result. The error alone does not diagnose Loki, S3, the gateway or a model. The Usage tab can be installed before a working local pipeline exists. Check discovery first.

## Quick start

Use a trusted Linux or macOS terminal, Python 3.9+ and a logged-in OpenShift CLI. Run from the extracted `repair-maas-usage-metrics` directory. The standalone `maas-usage.py` also runs directly without the `scripts/` prefix. Check context before doing anything else.

```bash
oc config current-context
oc whoami --show-server
python3 scripts/maas-usage.py check
```

The default check reads Kubernetes objects and rollout metadata. It skips Secrets and log bodies. Exit 0 means no flagged findings within the checks performed. Exit 1 means the check stopped, 2 means an item needs review and 3 means incomplete evidence with no other flagged findings. A NOTE can identify optional checks that could not run. Resource names and server addresses can be internal. Redact those before sharing.

| Observation | Next action |
|---|---|
| No matching PersesDatasource or dashboard reference | Check the operator and shared resources in sections 1–2 |
| Object exists, same red error | Test discovery and access for that user in section 2 |
| Legacy configuration or missing local usage storage | Confirm the intended architecture in section 3 |
| Loki, collector or proxy unhealthy, timeout or 5xx | Follow section 4 |
| Panels load, results empty | Check tenant settings and fresh MaaS traffic in sections 5–6 |
| Only My Usage fails | Check the personal datasource, tenancy proxy and authenticated identity |
| Any UNKNOWN or forbidden response | Resolve read access for the diagnostic operator. Absence is unconfirmed |

## 1. Check the installed release and ownership

Use the monitoring namespace printed by the checker. The default is `redhat-ods-monitoring`. Change `MON` if the DSCI uses a different namespace. The following are read-only.

```bash
MON=redhat-ods-monitoring
oc get csv -A -o custom-columns='NS:.metadata.namespace,CSV:.metadata.name,PHASE:.status.phase' \
  | grep -Ei 'rhods-operator|opendatahub|loki-operator|opentelemetry|cluster-observability|perses|rhcl'
oc api-resources | grep -Ei 'perses|lokistack|opentelemetrycollector|monitorings|dscinitialization'
oc get dscinitializations.dscinitialization.opendatahub.io \
  -o custom-columns='DSCI:.metadata.name,MONITORING:.spec.monitoring.namespace,STATE:.spec.monitoring.managementState'
oc get configs.maas.opendatahub.io default \
  -o custom-columns='CONFIG:.metadata.name,LEGACY:.spec.usageLogging,PHASE:.status.phase'
oc get deploy -A -o custom-columns='NAMESPACE:.metadata.namespace,DEPLOYMENT:.metadata.name,READY:.status.readyReplicas,DESIRED:.spec.replicas' \
  | grep -Ei 'maas-controller|perses|usage-logs|rhods-operator|odh-dashboard|rhods-dashboard'
```

- Confirm RHOAI 3.6 and that the OpenShift AI operator manages monitoring. If monitoring is removed, first review the cluster-wide effects and enable managed monitoring in the owning DSCInitialization through the normal platform configuration. A missing MaaS Config/default calls for checking MaaS enablement and the OpenShift AI operator. Do not invent a new Config to silence the message.
- Check the **installed** Cluster Observability Operator and Perses integration, Red Hat build of OpenTelemetry components and Loki Operator. Verify their controller workloads and APIs. Resolve failed install plans, missing dependencies, version skew or scheduling before applying configuration. For a missing Loki Operator, use the OpenShift console software catalog, select the Red Hat Loki Operator and a compatible channel and install scope for the cluster. Wait for Succeeded and an established LokiStack CRD. Avoid duplicate operators.
- Inspect the DSCI and, if present, the Monitoring resource for the status of `MonitoringReady`, `MonitoringStackAvailable`, `PersesAvailable` and `UsageLogsCollectorAvailable`. Versions differ in which conditions they publish. A missing field does not prove an outage.
- If this cluster still has a gateway/API-key 503, record it separately. It can prevent fresh successful usage, but it does not establish the cause of this datasource lookup failure. Keep model serving, subscriptions and RHCL unchanged during discovery.

## 2. Restore datasource discovery

`LokiDatasource` is the Perses plugin kind. Look for operator-managed `PersesDatasource` resources. The shared OpenShift AI dashboard names below come from upstream MaaS. Confirm them on the installed build. Portal copies with a `maas-portal-` prefix are separate.

| OpenShift AI tab | Expected shared datasource | Expected dashboard |
|---|---|---|
| Usage | `usage-logs-all` | `dashboard-4-maas-usage-logs-admin` |
| My Usage | `usage-logs-multi-tenancy` | `dashboard-5-maas-usage-logs` |

```bash
oc get persesdatasources.perses.dev -A \
  -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,PLUGIN:.spec.config.plugin.kind,OWNER:.metadata.ownerReferences[*].kind'
oc get persesdashboards.perses.dev -n "$MON" -o name
oc get persesdatasources.perses.dev usage-logs-all -n "$MON" \
  -o jsonpath='{range .status.conditions[*]}{.type}{" "}{.status}{" "}{.reason}{"\n"}{end}'
oc auth can-i list persesdatasources.perses.dev -n "$MON"
```

**Missing object or incorrect reference.** Check Config/default, the monitoring namespace, Perses APIs and the observed MaaS controller. Inspect logs locally. Use the actual deployment and namespace from section 1. The example counts selected messages without printing log lines. A zero count alone is inconclusive.

```bash
CTRL_NS=replace-with-observed-namespace
CTRL=replace-with-observed-controller-deployment
oc -n "$CTRL_NS" rollout status "deployment/$CTRL" --timeout=60s
oc -n "$CTRL_NS" logs "deployment/$CTRL" --all-containers --since=30m --tail=1000 \
  | grep -Eio 'skipping usage-logs resource|usage logs manifest path not configured|apply PersesDatasource|forbidden|no matches for kind|failed to apply|conflict' \
  | sort | uniq -c
```

| Evidence | Repair |
|---|---|
| Optional CRD skipped or no matches for kind | Restore the compatible Perses APIs and controller. Wait for reconciliation and check the two objects again. |
| Apply forbidden or admission refusal | Inspect the rejected operation, subject and resource. Restore the operator's original managed permissions or resolve the specific policy conflict with the platform owner. |
| Manifest missing, incompatible fields or partial upgrade | Complete the supported matching RHOAI operator and component rollout. Check admission and operator events before retrying. |
| Duplicate, wrong namespace or ownership conflict | Identify the declaring controller or GitOps source. Correct the conflicting declaration there. Preserve evidence and existing data. |
| Correct objects but wrong Perses project or selector | Compare metadata, labels, namespace selectors, status and ownership with a working operator-managed dashboard from the same release. Repair the operator configuration and let it regenerate the pair. |

**One bounded retry for a missed reconciliation.** If the underlying fault is fixed, the expected object is still absent, and this is a confirmed healthy, dedicated MaaS controller Deployment, a platform operator can restart just that controller to trigger its startup reconciliation. Confirm the target, ownership, rolling strategy and availability budget first. Obtain maintenance authorization for a possible interruption to MaaS reconciliation. Skip this if the workload is shared, controlled by a source that forbids manual changes, busy upgrading or stuck scheduling. This operational retry is optional and does not fix rejected manifests.

```bash
oc -n "$CTRL_NS" get deployment "$CTRL" \
  -o custom-columns='NAME:.metadata.name,STRATEGY:.spec.strategy.type,AVAILABLE:.status.availableReplicas,IMAGES:.spec.template.spec.containers[*].image'
```

Only after verifying the target and impact, run the following once.

```bash
oc -n "$CTRL_NS" rollout restart "deployment/$CTRL"
oc -n "$CTRL_NS" rollout status "deployment/$CTRL" --timeout=180s
python3 scripts/maas-usage.py check
```

If this fails, stop retries and collect the failed conditions, event reasons and component versions for Red Hat Support. Never copy the administrator datasource into My Usage, grant cluster-admin to a viewer, manually create a `LokiDatasource` CR, expose a Loki gateway or delete the Perses resources to force recreation.

**Both objects present.** Sign back in as the affected user and hard refresh Metrics. In browser developer tools, inspect the request that loads dashboards or datasources and compare its status and returned datasource names with the table. Check whether any Loki query is attempted. Do not export HAR, cookies, authorization headers, query bodies or raw usage records.

- HTTP 401 or 403 points to session or authorization. Verify the correct user role for Usage vs My Usage and the dashboard backend's access. An administrator's `oc auth can-i` result does not establish the browser identity's access. Restore the documented role mapping through the platform owner.
- HTTP 404, an empty list, or HTTP 200 without the requested name calls for checking the dashboard proxy path, selected Perses project, selectors and resource sync. If the correct pair is returned with the right kind, verify dashboard and plugin versions, refresh the session and check for a frontend defect.
- If discovery succeeds and a Loki query returns a timeout, TLS failure or HTTP 5xx, continue with section 4. A successful query returning no rows goes to section 5.

## 3. Configure local usage storage only when missing

OpenShift AI 3.6 uses Loki for these views. The separate Prometheus `usageMetricsDashboard` switch does not register a Loki datasource. An external exporter without local storage can be intentional. Confirm that a local store is required before changing a forwarding-only or shared design. The script declines automatic conversion, adopting a preexisting usage stack, replacing storage and changing an existing stack size.

Verify the approved S3-compatible bucket, its access policy, region, trusted TLS, lifecycle and data retention. Check CPU, memory, PVC capacity and the installed schema. The checker itself does not contact S3.

```bash
oc explain dscinitialization.spec.monitoring.usageLogs --recursive
oc explain dscinitialization.spec.monitoring.usageLogs.storage
oc get storageclasses.storage.k8s.io
oc get lokistacks.loki.grafana.com -n "$MON"
oc get resourcequota -n "$MON"
```

Use an existing approved Secret in the monitoring namespace when possible. The static S3 helper checks for `access_key_id`, `access_key_secret`, `bucketnames`, `endpoint`, `region`, `insecure` and `s3ForcePathStyle`. Use your version's documented identity workflow for token or token-cco mode. Do not substitute a MaaS API key.

**Optional Secret creation.** For a new dedicated bucket that already exists, replace the example values. Run this in a trusted terminal. Preview collects no keys. On creation the helper asks privately for S3 credentials and pipes the Secret directly to `oc`. It refuses overwrite. Add `--path-style` only if required by the object store. Use your approved secret manager instead when required.

```bash
python3 scripts/new-storage-secret.py --secret maas-usage-s3 \
  --endpoint https://s3.example.com --region us-east-1 --bucket example-maas-usage
```

**How to apply a preview.** Compare the target from `oc whoami --show-server` with the intended cluster. Repeat only the reviewed command with `--apply --server https://api.example.com:6443` using its actual URL. Run each independently from a private writable directory. Repair commands use a server dry run by default and check the target UID and resource version. The Secret helper previews its inputs locally and only creates a new Secret. Admission, storage credentials and operator reconciliation can still fail.

**Upgrade from 3.5 only.** If Config/default has `spec.usageLogging: true`, prepare storage and a migration window first. Disabling it can remove the legacy collector and interrupt collection. Retain old data and storage. Preview the single-field migration below and apply it before configuring the 3.6 pipeline. Skip when false or absent.

```bash
python3 scripts/maas-usage.py disable-legacy
```

**New local store.** Replace the Secret and storage class names. Preview the DSCI change. It targets `spec.monitoring.usageLogs.storage` and preserves unrelated monitoring settings. The tool expects the installed schema to confirm the selected fields. The change can allocate persistent resources. If a different initial size is needed, use `--size` only with a value explicitly offered by the installed DSCI and suitable for your environment.

```bash
python3 scripts/maas-usage.py enable-storage --secret maas-usage-s3 --storage-class REPLACE_WITH_CLASS
```

After applying, wait for reconciliation. If static storage exists already, use `python3 scripts/maas-usage.py check --check-secret` with appropriate Secret read access. Only key names for nonempty fields pass from `oc` to Python. The Kubernetes client must still read the underlying Secret. Values are never printed. Correct an invalid Secret through its owner and verify bucket access. Do not repoint an existing store to a fresh bucket.

## 4. Resolve backend readiness and query failures

```bash
oc get lokistacks.loki.grafana.com,opentelemetrycollectors.opentelemetry.io -n "$MON"
oc get pods,pvc,services -n "$MON" | grep -Ei 'loki|usage|perses|otel|collector'
oc get endpointslices.discovery.k8s.io -n "$MON" \
  -o custom-columns='SLICE:.metadata.name,READY:.endpoints[*].conditions.ready' | grep -Ei 'loki|usage|perses'
oc get events -n "$MON" --field-selector type=Warning --sort-by=.lastTimestamp \
  -o custom-columns='LAST:.lastTimestamp,OBJECT:.involvedObject.name,REASON:.reason' | tail -30
oc get nodes -o custom-columns='NODE:.metadata.name,DISK_PRESSURE:.status.conditions[?(@.type=="DiskPressure")].status'
```

- For local DSCI-managed storage look for `data-science-usage-logs-lokistack` Ready=True. Confirm the actual stack name before waiting on it. Investigate bucket access, S3 endpoint DNS, region, path style, CA trust, permissions and storage class. Repair the owning configuration. Never disable certificate verification.
- For Pending pods or unbound PVCs, read scheduling and provisioning events locally. Resolve documented quota, storage provisioner, node pressure or capacity constraints. Do not delete claims or shrink an existing store.
- Check `UsageLogsCollectorAvailable` and ready endpoints for `data-science-usage-logs-collector-headless` and `usage-logs-tenancy-proxy`. A missing collector can follow an unready LokiStack. Check certificate issuance, CA injection, service selectors and the intended network policy paths. Inspect events and bounded component logs locally. Avoid exporting data-plane logs.
- Confirm the dashboard can reach its configured query target. Repair the affected service, certificate or policy through its owner. Preserve tenancy isolation.

## 5. Check the default tenant only after discovery works

```bash
oc get maastenantconfigs.maas.opendatahub.io default-tenant -n models-as-a-service \
  -o custom-columns='PHASE:.status.phase,TELEMETRY:.spec.telemetry.enabled,ORG:.spec.telemetry.logs.captureOrganization,USER:.spec.telemetry.logs.captureUser'
oc get maasmodelrefs.maas.opendatahub.io gpt-oss-20b -n llm \
  -o custom-columns='MODEL:.metadata.name,RESOLVED_TENANT:.status.resolvedTenantRef,PHASE:.status.phase'
oc get envoyfilters.networking.istio.io -A -o name | grep maas-model-access-logs
```

Use the gateway and model for the active tenant. An absent or differently named filter needs confirmation against the installed release. If the model remains Pending, resolve serving first or use another Ready model permitted by the test subscription.

For this lab the only automated tenant target is `models-as-a-service/default-tenant`. Red Hat documents organization capture enabled and user capture disabled by default. Check the actual stored settings and obtain approval for the resulting collection. Enabling telemetry can reactivate existing personal capture settings. Preview the following only if telemetry is disabled or should be explicitly enabled.

```bash
python3 scripts/maas-usage.py enable-telemetry
```

Add `--capture-organization` to explicitly enable organization attribution or `--capture-user` only for approved per-user attribution. The tool does not change either field without the corresponding flag. It never issues an inference or requests a MaaS API key.

## 6. Verify with a fresh request

1. Run `python3 scripts/maas-usage.py check` again. Confirm that both references resolve, services have ready endpoints, and the red datasource messages disappear after refreshing the dashboard.
2. With approval, open the existing test UI, select **MaaS gateway** and a valid subscription key. Confirm the default-tenant model is Ready. Record the time and send a harmless prompt such as “Reply with the word green.” Prefer non-streaming. Confirm HTTP 2xx. Direct NeMo bypasses the gateway and cannot validate MaaS showback.
3. For a comparison, send one request per authorized subscription. Never paste keys into reports. A 401, 403, 429 or 503 requires separate gateway, policy, rate-limit or serving triage before claiming success.
4. Open **Observe & monitor → Metrics → Usage**, clear filters, choose a window covering the requests and refresh after ingestion. Look for new requests and tokens, then narrow by model and subscription. Background traffic and rolling windows can affect totals.
5. Check **My Usage** as the matching key owner when individual attribution is enabled. Verify that another user's data is inaccessible. When capture is disabled, distinguish an empty personal view from failed datasource resolution. Do not enable capture just to populate a chart.

## 7. Recovery and handoff

On a patch attempt, the script saves a private `maas-usage-*.json` receipt with target, UID, previous field presence and requested values. It records intent, not confirmation. Check the live state after any timeout. No Secret values are stored.

- For telemetry, compare the UID and current fields against the receipt. Through the approved configuration owner restore only the changed booleans to their earlier values or remove a previously absent field. Leave subsequent edits intact. Prior log records remain subject to retention.
- For a migration rollback, confirm the prior collector and destination remain valid and plan a supported transition before changing the legacy flag. Avoid duplicate pipelines.
- For storage, pause and assess retention, backups and consumers. Removing the DSCI storage block can cause operator cleanup. Keep the Secret, LokiStack, PVCs and bucket intact until an approved recovery plan exists.
- For a failed controller retry, inspect rollout status, events and the operator source. Do not loop restarts.

For escalation provide the redacted check summary, installed versions, relevant condition reasons, tab, time window, identity role and HTTP status only. Treat the actual cluster as unverified until a real user sees successful queries and fresh data.

## References

- [Red Hat OpenShift AI 3.6 MaaS observability and usage logging](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-maas_observability). See the Loki-based showback section. Red Hat identifies the MaaS observability dashboard as Technology Preview.
- [Red Hat OpenShift AI 3.6 usage log forwarding](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-configure_usage_log_forwarding_ai_grid).
- [Upstream MaaS observability setup](https://opendatahub-io.github.io/models-as-a-service/dev/observability/setup/) and [controller resource mapping](https://github.com/opendatahub-io/models-as-a-service/blob/129dd820801f/maas-controller/pkg/controller/maas/self_deployment_controller.go). Use these for discovery clues. Verify the installed build before remediation.
- [Upstream Open Data Hub storage API](https://github.com/opendatahub-io/opendatahub-operator/blob/main/docs/api-overview.md#lokistorageconfig). Live CRDs and supported product documentation take precedence.

To rerun the bundled offline tests without a cluster, use `python3 -B -m unittest discover -s scripts -p 'test_*.py'`.
