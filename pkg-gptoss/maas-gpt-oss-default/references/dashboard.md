# Dashboard workflow for the existing GPT-OSS deployment

Sign in as an OpenShift AI administrator. Go to **Settings → MaaS governance → Subscriptions**. Clear the filters and search for `gpt-oss-20b`. The supplied inventory showed two existing plans named `gpt-oss-20b-free` and `gpt-oss-20b-premium`. Both reference the `llm` project. They are preserved.

```bash
oc get maassubscriptions -n models-as-a-service \
  -o custom-columns='PLAN:.metadata.name,PHASE:.status.phase,MODEL_NS:.spec.modelRefs[*].namespace,REF:.spec.modelRefs[*].name'
bash scripts/switch.sh smoke
```

Use an existing key for an authorized plan. The smoke test sends a benign request and verifies the default model can respond. It cannot establish guardrail behavior.

## Optional preview when external models conflict

The last default-tenant inventory contained two external models, `ng-maas-privacy/guard-privacy` and `ng-maas-ticket/guard-ticket`. When they still use this tenant, native guardrail changes are blocked. Use this optional workflow only when two additional demonstration rows are desired. It keeps serving on the existing default-tenant model.

```bash
bash scripts/preview.sh plan
bash scripts/preview.sh apply
bash scripts/preview.sh status
```

The plan validates missing objects with server dry-runs. Do not apply the printed list directly. The preview uses two empty tenant-specific OpenShift groups, one paired `MaaSAuthPolicy` and two `MaaSSubscription` resources. It accepts a Pending reference only when it already resolves to this tenant. Admission or the dashboard may require a Ready model. It makes no inference request, issues no API key and attaches no guardrails.

| Preview row | Tokens per minute | Priority |
|---|---:|---:|
| `preview-oss-pii-only` | 20,000 | 10 |
| `preview-oss-protected` | 30,000 | 20 |

Keep both groups empty. Adding members could grant access without the illustrated checks. Do not present these rows as active protection. The administrator page and personal key selector serve different purposes.

If the tab is unavailable, check dashboard administrator privileges and `OdhDashboardConfig.spec.dashboardConfig.modelAsService`. If the rows are missing, check controller conditions, dashboard filters and the subscription list response in the browser Network panel. Never share raw authorization headers or cookies.

## Remove the optional preview

```bash
bash scripts/preview.sh cleanup
```

The script checks labels, grants and membership before removing the five preview objects. It stops on unexpected changes. This leaves the original plans, the default model, the stopped lab service and native checks untouched.
