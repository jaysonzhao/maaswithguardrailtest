# LLM Utilization — backend evidence (sanitized)

Cluster: https://api.ocp.qmgmn.sandbox483.opentlc.com:6443 · identity: admin
Collected: 2026-12-19T08:0x–08:3xZ · kit: rhoai-llm-utilization 1.0.0 (checksums OK)

## Inventory

`scripts/utilization.py check` → exit 2 (review), no errors.

- `dashboard-3-llm-d-utilization-admin` (LLM Utilization), 7 panels, conditions Available=True / Degraded=False.
- Peers `dashboard-2-llm-d-traffic-admin`, `dashboard-4-llm-d-performance-admin`: same variant, same source, same common variables.
- Only review flag on all three: "Scoped datasource with wildcard All. Check concrete namespace parameters."
- Datasource `data-science-prometheus-datasource` (default): Prometheus, proxy to the Thanos querier namespace proxy,
  `queryParams.namespace = ${namespace:queryparam}`.
- Datasource secrets referenced by all five Perses datasources are absent in `redhat-ods-monitoring`
  (they are not used by the dashboard's own `/perses/api` route).

## Upstream behaviour (read-only, admin token, TLS verified against the service CA)

| Request to the Thanos querier namespace proxy | Result |
|---|---|
| instant query, `namespace=llm` | 200, data |
| instant query, `namespace` absent | 400 `Bad Request. The request or configuration is malformed.` |
| instant query, `namespace=` (empty) | 400 `The "namespace" query parameter must be provided.` (prom-label-proxy) |
| instant query, `namespace=.*` | 200, zero series (that proxy matches the label exactly) |
| instant query, `namespace=All` | 200, treated as a literal label value |

## Metrics behind the panels (scope `namespace=llm`)

| Metric | Result |
|---|---|
| `kserve_vllm:num_requests_running` | 2 series, `exported_namespace=llm`, models `gpt-oss-20b` and `tinyllama-1.1b-chat-v1.0` |
| `kserve_vllm:num_requests_waiting` | present |
| `vllm:num_requests_running` (raw) | present |
| `accelerator_gpu_utilization` | **0 series** in `llm` |

Cluster has GPUs (two nodes report 8 and 2 `nvidia.com/gpu`), but no accelerator series carry the `llm` scope.

## Request path

Browser → RHOAI dashboard `/perses/api/...` → Perses → datasource proxy → Thanos querier namespace proxy.
The dashboard route requires an OAuth-injected token, so it could not be replayed with a CLI token
(it answers 500 "No access token provided by oauth" to a bearer token). All conclusions above come from
the Perses objects and the upstream proxy, not from the browser.

## Conclusion

The page-wide "Bad Request" is produced by the namespace-enforcing proxy when the request carries no
project scope (missing or empty `namespace`). Dashboard definitions, datasource and metrics are intact.
Nothing was changed in the cluster.
