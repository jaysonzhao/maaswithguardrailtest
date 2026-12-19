# Operations and presenter notes

## Native deployment settings

Run from the unpacked skill directory. Set overrides with `export` so all invocations see the same values. Use a new tenant name and new model project for a parallel demo.

| Variable | Default | Meaning |
|---|---|---|
| TENANT | models-as-a-service | Operator-managed default tenant. Select a separate tenant explicitly. |
| MODEL_NS | oss-${TENANT} | Project for GPT-OSS and its MaaSModelRef |
| MODEL_REF | gpt-oss-20b | Published MaaSModelRef name |
| REUSE_MODEL | 0 | Use 1 to reference an existing Ready local model |
| SA_NS | MODEL_NS for new models, oss-${TENANT} for reuse | Project for the two live service accounts |
| ACCEPT_TENANT_PII | unset | Acknowledge shared PII impact by exact tenant name. Never bypasses the external-model checks. |
| DSC, APPS_NS | default-dsc, redhat-ods-applications | Cluster resource and location of the built-in NeMo configurations |
| MGMT_NS, GW_NS | ai-tenants, openshift-ingress | Tenant administration and gateway namespaces |
| DEFAULT_INFRA | redhat-ai-gateway-infra | Default DB Secret location on a fresh installation |
| CERT_NAME | Ingress default, then router-certs-default | TLS Secret name in the gateway namespace |
| BASE_HOST, MAAS_HOST | Base and selected tenant HTTPS listeners | Use exact DNS names without scheme or path when listeners are ambiguous |
| CA_BUNDLE | System trust | PEM CA file for both MaaS HTTPS endpoints. No insecure TLS switch. |
| PII_MODE | both | Input and Output. Set input explicitly only for input-only demonstrations. |
| MODEL_URI | oci://registry.redhat.io/rhelai1/modelcar-gpt-oss-20b:1.5 | ModelCar. Override with an equivalent mirrored URI for disconnected installations. |
| LLM_VERSION | v1alpha1, with served v1alpha2 fallback | Use the installed version and server validation |
| MODEL_ID | Exact model reference or canonical publisher path | Set the precise catalog identifier only if discovery uses a different format |
| SHOW_OUTPUT | 1 | Use 0 for a pass/fail-only demo |

Never submit the unrendered files directly. The templates in `assets/` are rendered by `scripts/maas.sh`. The gateway and optional passthrough Route use a tenant-specific hostname and namespace label. The tenant patch in `assets/tenant-pii.json` is one selection. The script checks for conflicting entries and guards the patch with resourceVersion. The model pods and NeMo provider use separate namespaces. The operator determines the final NeMo Deployment name.

## Walk through the resource chain

```bash
source scripts/common.sh
discover_tenant
printf '%s %s %s\n' "$TENANT" "$TENANT_NS" "$MAAS_URL"
oc get aitenant "$TENANT" -n "$MGMT_NS" -o json | jq '{phase:.status.phase,checks:.spec.guardrails}'
oc get maastenantconfig default-tenant -n "$TENANT_NS"
oc get llminferenceservice,maasmodelref -n "$MODEL_NS"
oc get maasmodelref "$REF" -n "$MODEL_NS" -o json | jq '.status|{resolvedTenantRef,phase,endpoint,conditions}'
oc get nemoguardrails oss-nemo -n "$TENANT_NS" -o json | jq '{workloads:.status.workloadNamespace,phase:.status.phase,configs:.spec.nemoConfigs}'
oc get aiguardrail oss-checks -n "$TENANT_NS" -o json | jq '{checks:.spec.checks,conditions:.status.conditions}'
oc get maasauthpolicy oss-demo-access -n "$TENANT_NS" -o json | jq '.spec'
oc get maassubscription oss-pii-only oss-protected -n "$TENANT_NS" -o json | jq '.items[] | {name:.metadata.name,owner:.spec.owner,models:.spec.modelRefs}'
oc get authpolicies.kuadrant.io -n "$GW_NS"
oc get tokenratelimitpolicies.kuadrant.io -n "$MODEL_NS"
```

Show the PII selection on the AITenant. The protected subscription adds one input check for the selected model. The PII-only subscription does not remove inherited checks. Both accounts have no added OpenShift role bindings. Their MaaS entitlement comes from the authorization policy and subscription owner. The token limits are 20,000 and 30,000 per minute, respectively. The two limits are kept distinct for this comparison.

Run `bash scripts/demo.sh all`. Each run uses a TokenRequest per service account, then POSTs the subscription name to `/maas-api/v1/api-keys`. It reads the exact matching ready model from `/maas-api/v1/models` and calls `/v1/chat/completions` over the tenant Gateway. It never calls a model pod or a standalone NeMo inference route. It sends no subscription header to override a bound key. Each case prints the HTTP status and verdict. The synthetic override request is identical across both keys. Only a classifier-specific rejection counts as a block. For the email echo, the script expects a recognizable marker such as `<EMAIL_ADDRESS>` or `[EMAIL]`. Free-form model refusals and missing markers fail the masking assertion conservatively.

## Troubleshoot by symptom

| Symptom | Inspect and correct |
|---|---|
| DSC ready but API unavailable | Inspect `ModelsAsAServiceReady`, default tenant configuration, PostgreSQL reachability, DB key name and the per-tenant API service. Use `/maas-api/health` through verified TLS. |
| Gateway not programmed | Verify GatewayClass, ingress certificate, service port 443, load-balancer address availability, Route host, and `HTTPRoute` parent conditions. Allow time for DNS. Confirm both model and infrastructure namespace selectors match. |
| HTTP 500 or auth unexpectedly succeeds | Inspect Kuadrant readiness, Authorino cert, TLS bootstrap, AuthPolicy and TokenRateLimitPolicy enforcement. Stop the demo if unauthenticated traffic succeeds. |
| Model pending | Check real GPU capacity, quota, scheduling gates, Kueue, driver/runtime versions, model registry access, startup logs and scratch disk. A fake GPU or a tainted lab node cannot validate inference. |
| ModelRef not ready | Check the resolved tenant, gateway parent, model namespace, service account identities, authorization and both subscription references. Retry deployment with the same settings after fixing the issue. |
| Provider Error or stuck rollout | Inspect the NeMo CR status and the provided infrastructure namespace. Check init container status and pod events before restarting anything. `no space left on device` needs worker storage remediation. |
| OutputChecksUnsupported | Inspect `spec.apiTranslation.enabled`. Keep API translation unchanged. Use an isolated compatible tenant or explicitly select `PII_MODE=input`. |
| HTTP 200 with guardrail_error | Examine output rewriting and any returned tool calls. Some 3.6 configurations fail closed when masking output. Retry input-only only if acceptable. |
| Empty 403, quota, timeout or permission error | Check request logs and classifier evidence. A gateway rejection without a classifier marker is inconclusive. Verify both subscriptions, processor rollout and the old replicas draining. |
| PII test has no marker | Compare the returned synthetic text with the configured mask format and inspect the gateway verdict. Do not treat a refusal or omitted address as proof. |
| API key revocation failed | Use the printed ID and the original service account identity to revoke that key. Check expiry and review the key list for an interrupted create. Never revoke a whole tenant to clean up a demo. |

```bash
source scripts/common.sh
discover_tenant
INFRA=$(oc get maastenantconfig default-tenant -n "$TENANT_NS" -o jsonpath='{.status.infraNamespace}')
oc get nemoguardrails oss-nemo -n "$TENANT_NS" -o json | jq '.status'
oc get pods -n "$INFRA" -o wide | grep -E 'oss-nemo|maas-api'
oc get pods -n "$MODEL_NS" -o wide
oc get events -n "$INFRA" --field-selector type=Warning --sort-by=.lastTimestamp | tail -20
oc get events -n "$MODEL_NS" --field-selector type=Warning --sort-by=.lastTimestamp | tail -20
oc get deployments -n "$GW_NS" | grep payload-processing
oc get nodes -o custom-columns='NODE:.metadata.name,DISK_PRESSURE:.status.conditions[?(@.type=="DiskPressure")].status'
```

For a single worker, read free node and image filesystem space before any large pulls.

```bash
NODE=replace-with-worker-name
oc get --raw "/api/v1/nodes/$NODE/proxy/stats/summary" | jq '.node | {node:.nodeName,nodeFreeGiB:(.fs.availableBytes/1073741824|floor),imageFreeGiB:(.runtime.imageFs.availableBytes/1073741824|floor)}'
```

## Retirement and recovery

Use the cleanup command in [native deployment](native.md) only for retiring native workloads. If provisioning failed halfway, inspect remaining resources, correct the failure and rerun with the original variables. Commands are sequential and do not implement transactions. The script does not silently disable the platform, purge a database, or remove unrelated policies.

For full retirement, separately inventory the retained Gateway, passthrough Route, memberships, API keys, services, infrastructure namespace label and project contents. Confirm no other consumers and explicitly authorize infrastructure removal. Follow Red Hat's tenant deletion procedure, verify key revocation and review residual namespaces and load balancers. Do not remove the default tenant or a shared certificate, Secret, gateway, database or namespace.
