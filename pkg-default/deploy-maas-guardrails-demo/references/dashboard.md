# Dashboard preview and verification

On the reported installation the governance tab showed exactly the eight subscriptions in `models-as-a-service`. Both custom-tenant subscriptions had reconciled, and the active authorization policy listed both service accounts. Treat the table scope as an observation on this installation. Other patch releases can differ.

## Check the preview

Use the same account in the dashboard and CLI. The admin subscription table is separate from the personal API key selector.

```bash
oc auth can-i list maassubscriptions.maas.opendatahub.io -n models-as-a-service
oc get maassubscriptions -n models-as-a-service \
  -o custom-columns='PLAN:.metadata.name,PHASE:.status.phase,MODEL_NS:.spec.modelRefs[*].namespace,REF:.spec.modelRefs[*].name'
oc get maasauthpolicy preview-oss-access -n models-as-a-service
oc get groups.user.openshift.io -l app.kubernetes.io/managed-by=oss-dashboard-preview \
  -o custom-columns='GROUP:.metadata.name,USERS:.users'
```

The groups must have no users. The two preview subscriptions and the preview policy refer only to the existing local GPT-OSS model. Their subject groups are unique to this tenant UID. The preview creates two cluster-scoped groups, so use an account allowed to manage OpenShift groups. A group or policy owned by another deployment stops creation. If the cluster uses external OIDC, review identity mappings separately.

If the table is empty, check administrator access and `spec.dashboardConfig.modelAsService` on `OdhDashboardConfig`. When only specific rows are absent, clear the filters, refresh the tab and inspect the subscription list response in the browser Network panel. Do not share access tokens, cookies, request headers or a raw HAR file.

## Inspect a Pending GPT-OSS reference

```bash
oc get maasmodelref gpt-oss-20b -n llm -o json |
  jq '{kind:.spec.modelRef.kind,tenant:.status.resolvedTenantRef,phase:.status.phase,conditions:.status.conditions}'
oc get llminferenceservice gpt-oss-20b -n llm -o json |
  jq '{gateway:.spec.router.gateway.refs,conditions:.status.conditions}'
oc get httproutes.gateway.networking.k8s.io -n llm -o json |
  jq '.items[] | {name:.metadata.name,parents:.spec.parentRefs,status:.status.parents}'
oc get pods -n llm
oc get events -n llm --field-selector type=Warning --sort-by=.lastTimestamp | tail -20
```

If the controller rejects a preview because the referenced model is pending, fix its reported readiness condition first or use a different, verified local GPT-OSS-20B reference in the default tenant. For a reference with a different name or project, export `PREVIEW_MODEL_NS` and `PREVIEW_MODEL_REF` consistently for every preview command. Never infer that an unrelated model belongs to this tenant based only on the name. Do not change the existing backend for a preview.

## Presenter sequence

1. Show the two `preview-oss-` rows, token limits, priorities, local project and empty groups. State that these rows demonstrate subscription administration.
2. Show the real policy selectors in the terminal.

```bash
oc get aitenant rails-lab -n ai-tenants -o json | jq '.spec.guardrails'
oc get aiguardrail oss-checks -n ai-tenant-rails-lab -o json | jq '.spec.checks'
oc get maassubscription oss-pii-only oss-protected -n ai-tenant-rails-lab -o json |
  jq '.items[]|{name:.metadata.name,phase:.status.phase,checks:.spec.modelRefs[0].guardrails}'
bash scripts/rails-lab.sh all
```

3. Point out the selected `rails-lab` gateway and the returned model ID. Compare gateway admission with a classifier-specific rejection. The only keys issued during this workflow belong to the two isolated service accounts.
4. If a private CA is required, use `CA_BUNDLE`. For multiple HTTPS listeners on the lab gateway, set `LAB_HOST` to its concrete host. The wrapper rejects the default gateway. It checks the original demo resource names and stops if they have drifted.

## Recovery

The preview uses create-only writes after checking all names and server dry-runs. Kubernetes does not make these writes atomic. After an interruption, run `bash scripts/preview.sh status`, inspect any reported differences, then rerun `apply` or `cleanup`. Never put real users into the preview groups. If a group has acquired members, review and remove unintended entitlements through the administrator before retrying cleanup.
