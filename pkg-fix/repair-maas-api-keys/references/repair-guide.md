# OpenShift AI MaaS dashboard recovery

**Version 1.0.0** · OpenShift AI 3.6 · OpenShift 4.22 · default tenant `models-as-a-service`

Use this guide for **Error loading API keys — Service Unavailable**, failed subscription selection, or a failing governance table. A 503 identifies a failed request. The page alone cannot establish which component returned it.

## First five minutes

Run from the unpacked directory. The same script works as a standalone download if you omit `scripts/`. It needs Python 3.9+ and a logged-in `oc` on Linux or macOS. No MaaS key or Python package installation is needed.

```bash
oc whoami --show-server
oc whoami
python3 scripts/maas-doctor.py check --logs
```

Check the first two outputs before sharing anything. The report includes server and listener hostnames, namespaces and workload names. Redact them as needed. The log option examines up to 200 recent lines per selected container and prints recognized error categories only. Omit `--logs` for a metadata-oriented check. The default command does not retrieve a login token for gateway probes, read a Secret, run a model, or change cluster resources.

**Capture the failing request.** In the affected user's browser, open Developer Tools → Network, reload the OpenShift AI page and select the failing fetch or XHR. Record only its method, path without query parameters, HTTP status, timestamp and response type such as HTML or JSON. Compare the API keys page, the subscription selection list and **Settings → MaaS governance → Subscriptions**. Do not copy request headers, response bodies, cookies, key IDs, bearer tokens, HAR files or “Copy as cURL” output.

| Surface | What to check |
|---|---|
| Dashboard API keys and user subscription selection | The dashboard backend, tenant discovery, MaaS gateway, Authorino, API and database |
| Settings → MaaS governance → Subscriptions | Kubernetes access to `maassubscriptions.maas.opendatahub.io` and dashboard tenant scope. The count can differ from a user's subscriptions |
| OpenShift console → Home → Guardrail Lab | Separate plugin proxy, tester permission and key inputs. Reinstalling the plugin does not repair the OpenShift AI management path |

The earlier cluster inventory showed default gateway `openshift-ingress/maas-default-gateway` and two external model references. The checker discovers the running API project. It does not change native guardrail bindings, the GPT-OSS model, external models, subscriptions, dashboard configuration or the rails-lab model.

## Separate the gateway from the service

Use the exact HTTPS listener hostname printed by the check. Confirm it belongs to this cluster before passing it to the tool. Replace the example value below. Do not include a scheme, path, port or wildcard.

```bash
HOST=maas.apps.example.org
python3 scripts/maas-doctor.py verify --gateway-host "$HOST"
```

For a private ingress issuer, add `--ca /path/to/trusted-ingress-ca.pem`. For direct health checks use the following independently or combine the options.

```bash
python3 scripts/maas-doctor.py check --backend
python3 scripts/maas-doctor.py check --check-db --logs
```

- `--backend` starts an ephemeral `oc port-forward` bound only to 127.0.0.1. It verifies the service DNS identity with the cluster service CA and calls `/health` and `/health/database` on one selected pod. It closes the forward on exit. It needs access to the Service, pods, `pods/portforward`, and `openshift-config-managed/service-ca-bundle`. A 401, 403, 404 or 405 from the optional database diagnostic can mean it is unavailable in the installed version. A port-forward bypasses the normal ingress path and does not establish gateway reachability.
- `--check-db` requests only the named, referenced Secret through `oc` with a presence template. This requires permission to get the whole Secret. The Python report receives a presence marker only. A present key can still hold stale credentials. No existing Secret is decoded or printed by the tool.
- `verify` sends an unauthenticated health request to the explicitly trusted gateway. It requires a current management HTTPRoute targeting the selected API, matching HTTPS listener, verified TLS, and a 200 JSON health response before sending the current `oc` login token. Requests use direct connections without redirects or environment proxies. Check local network access on a bastion if corporate proxies are required. No token is placed in shell history, subprocess arguments or a report.
- The authenticated comparisons use the operator's current login. If the affected user cannot inspect tenant and gateway objects, the tool can stop before sending any credential. In that case use the operator for the infrastructure checks and the affected user's browser for the application requests. Avoid granting broad privileges to make a probe work.

| Probe | Interpretation |
|---|---|
| `GET /maas-api/health` | Verified JSON health at the gateway. HTML, redirects and connection failures stop token probes |
| `GET /maas-api/v1/tenants` | Can the dashboard discover tenant gateways? Check hostname, listener attachment and external addresses on failure |
| `GET /maas-api/v1/subscriptions` | Subscriptions visible to that identity. A successful empty list calls for a membership check |
| `POST /maas-api/v1/api-keys/search` with `{}` | Read-only metadata search. On 404 or 405 the tool also tries legacy `GET /maas-api/v1/api-keys`. The tool never calls the create endpoint |

The probes report status, shape and a page count when recognizable. An unrecognized response is a gap. A user may legitimately have no keys. Never create, revoke or rotate keys to test whether a list can load.

## Interpret the evidence

| Finding | Next investigation or repair |
|---|---|
| Gateway health is HTML 503, direct health succeeds | Check the admitted OpenShift Route host and service, correct TLS termination and port, gateway EndpointSlices, stale DNS or load balancer, and the listener certificate. LoadBalancer topologies may have no OpenShift Route |
| API and gateway have no ready endpoints | Identify which Deployment lost replicas first. Inspect pod scheduling, readiness, image pull and mount failures. For API replica count zero, use the scoped resume procedure below only after confirming intent |
| Gateway is ready, HTTPRoute `Accepted=False` with `NotAllowedByListeners` | Compare the actual HTTPRoute namespace labels with the corresponding HTTPS listener selector. A different hostname, section, parent or allowed kind needs a different fix |
| HTTPRoute `ResolvedRefs=False` | Check the actual backend Service and its Service port, cross-namespace ReferenceGrant and BackendTLSPolicy. Restore the reconciler's desired manifest. Do not substitute the container port blindly |
| API service healthy but discovery fails | Look for a gateway hostname extraction error. Confirm an external listener hostname, attached routes and usable address. ClusterIP plus Route can require an explicit listener hostname. Check DNS and certificate coverage before changing shared listeners |
| Database error, CreateContainerConfigError, CrashLoopBackOff or unhealthy database check | Confirm active namespace, actual Secret reference, original PostgreSQL service, database access, schema migrations, TLS CA and network egress. Resolve connection pool limits, read replica failures or authentication errors with the database owner |
| Key search fails, user subscriptions work | Narrow investigation to API key storage, handler, migration, database pool and configured read replica. This pattern alone does not prove a database fault |
| 401 or 403 | Reauthenticate the same user and inspect the MaaS AuthPolicy, Authorino, token review audience and membership. Check Kubernetes permissions separately for governance. Do not disable authorization |
| 429 | Check limits and wait for the retry window. No restart indicated |
| Management probes pass for the same login, UI still fails | Compare exact browser route, dashboard backend container readiness, gateway override, DNS resolution, proxy and CA trust in the dashboard project. Review the dashboard logs at the recorded time. A working bastion connection does not establish dashboard pod connectivity |
| API checks return 200 but the expected plan is missing | Confirm the selected tenant, user and groups, active subscription and model mapping. For the default governance view use `oc auth can-i list maassubscriptions.maas.opendatahub.io -n models-as-a-service`. Do not recreate the plans |

**Scope of automated changes.** The following four actions are deliberately narrow. A preview does not modify any resource. If the operator, GitOps or an external secret manager owns the failing field, repair its source of truth. Review the expected impact and any conflicting automation first. If an action is refused, resolve the reported discrepancy instead of removing the safeguards.

## Preview and apply one repair

Run only the matching preview.

```bash
# A specific missing gateway selector label on the rejected management HTTPRoute namespace
python3 scripts/maas-doctor.py repair attach-route

# An unintentionally stopped default MaaS API
python3 scripts/maas-doctor.py repair resume-api

# Missing original database connection Secret
python3 scripts/maas-doctor.py repair restore-db

# An existing database Secret was already corrected by its owner
python3 scripts/maas-doctor.py repair restart-api --after-db-update
```

The preview prints the cluster API URL and confirmed backend namespace to use. Repeat the selected command with the exact `--apply --api-namespace PROJECT --server URL` arguments from that preview. For example, if the only confirmed issue is the missing gateway label, an apply command has this form.

```bash
python3 scripts/maas-doctor.py repair attach-route \
  --api-namespace redhat-ai-gateway-infra \
  --server https://api.example.org:6443 --apply
```

Replace both sample values with the reviewed target. No repair runs automatically after a check. A preview exit code of 0 indicates an eligible plan only.

### 1. Attach the route

The checker requires the default tenant and exact Gateway, a single management route with an actual `/maas-api` path prefix pointing to the same project's Service, a matching HTTPS listener and a current rejection. Only a single missing `maas.opendatahub.io/gateway-access=true` or `maas-gateway-access=true` match label is eligible. Complex selectors and existing conflicting values require review. A namespace label can make other routes eligible and can interact with network policies. Check every use of that label before applying. No listener is changed.

After applying, the script waits for acceptance and resolved backend references. To reverse the label addition, first verify that this run introduced it, the value is still `true`, and no other route depends on it. Remove only that exact label under the platform owner's change process.

```bash
# Use only for the specific label actually added
oc label namespace "$API_NS" "$ADDED_LABEL"-
```

### 2. Resume the API

Only a nonpaused `maas-api` Deployment at zero replicas and with no matching HPA qualifies. Confirm that maintenance is over and that the platform owner intends a running API. The action sets the desired replica count to one, checks rollout, and reruns diagnostics. For a managed replica count, restore the declared value in its owner. Reversing to zero interrupts key operations and should only be done if that outage is intended.

### 3. Restore an absent database Secret

The current API Deployment must explicitly reference `maas-db-config/DB_CONNECTION_URL`, have at least one desired replica and no available replica, and its Secret must be absent. The helper never replaces a Secret with a missing field or stale value. If a Secret exists, use its authorized owner to correct the field and preserve other keys such as `DB_READ_CONNECTION_URL`. A controller namespace copy may have stale credentials after an infrastructure migration.

For an unmanaged missing Secret, enter the original database connection URI at the private prompt after approval. Use the same database, schema, user and trusted CA as before. Prefer `sslmode=verify-full` with a valid CA and hostname. URI parsing does not verify the database identity. Do not initialize a new database. The tool uses `oc create -f -` with data on stdin. It does not place the URI in arguments, a file or an apply annotation. Use a trusted terminal with session and request-body capture disabled. Where other secret keys or external management are required, recover the full authoritative Secret through the existing manager.

If a bad connection is restored, recover the original Secret version from the authorized manager, verify the DB endpoint, and reload only the API. Avoid deleting the Secret as a rollback.

### 4. Reload a corrected environment variable

`restart-api --after-db-update` is an operator attestation that the credential was already corrected. Use it only when running API pods still need to load that change. It performs a version-guarded rollout of the API Deployment and checks status. A restart can interrupt requests. It cannot fix a bad URI, SQL permissions, DNS or a blocked TCP port. Do not repeatedly restart failing pods. There is no database or image rollback in this action.

## Manual investigation for other causes

Use these read-only commands where the report indicates missing evidence. Set `API_NS` to the actual API project. If a route lives elsewhere use that project's name instead. Use local output only and redact hostnames or identities before sharing.

```bash
oc get maastenantconfigs.maas.opendatahub.io default-tenant -n models-as-a-service \
  -o jsonpath='{.status.infraNamespace}{"\n"}'
oc get deployments.apps -A -o custom-columns='PROJECT:.metadata.namespace,NAME:.metadata.name,READY:.status.readyReplicas' |
  grep -E 'maas-(api|controller)|rhods-dashboard|odh-dashboard|authorino'
oc -n "$API_NS" get pods,svc,endpointslices,networkpolicy
oc -n "$API_NS" get httproutes.gateway.networking.k8s.io
oc -n "$API_NS" get authpolicies.kuadrant.io
oc -n openshift-ingress get gateways.gateway.networking.k8s.io maas-default-gateway \
  -o jsonpath='{.spec.listeners[*].hostname}{"\n"}{.status.listeners[*].attachedRoutes}{"\n"}'
oc -n openshift-ingress get routes,svc
oc get kuadrants.kuadrant.io -A
```

For an ingress failure, compare the intended DNS name, admitted Route host and backend, Service endpoints and certificate provisioning. Correct stale DNS in its managed zone. For gateway-to-API trust failures, restore the serving certificate and service CA reference used by the installed controller. For a denied connection, compare current network policies with the release-specific platform configuration. Restrict any correction to the verified required peers and ports. Preserve the existing authentication and network isolation.

## Close the incident

1. Run the same `check` and `verify --gateway-host HOST` commands again. Confirm that the original failure cleared and that the endpoint counts, route status and dashboard backend are healthy.
2. Reload the affected user’s API keys and subscriptions pages in OpenShift AI. Recheck the original network request. An empty list can be a successful result for a user with no keys. Verify expected subscriptions against membership.
3. If the OpenShift console plugin is in scope, test it separately using already authorized credentials after management recovery. No Group, tenant, subscription, Secret or key re-creation is necessary to validate a page refresh.
4. Record what changed and what is still unknown. If a write timed out, inspect the target before repeating it. A returned failure after submission may mean that the change applied but its verification did not finish.

Exit codes are `0` when selected checks pass or a preview is eligible, `1` for detected failures, `2` for invalid input or a stopped action and `3` for gaps without confirmed failures. Warnings and notes still need interpretation. A check without `--gateway-host` makes no claim about the user API.

## References and version scope

The tool is tailored to the observed OpenShift AI 3.6 default tenant. The architecture and API examples below span Red Hat guidance and upstream releases. Confirm custom names and version-specific endpoints against the installed resources.

- [Red Hat dashboard architecture](https://developers.redhat.com/articles/2026/08/18/architecting-the-red-hat-openshift-ai-dashboard-for-models-as-a-service)
- [MaaS management endpoint validation](https://opendatahub-io.github.io/models-as-a-service/dev/install/validation/) and [API endpoint overview](https://opendatahub-io.github.io/models-as-a-service/dev/reference/maas-api-overview/)
- [Gateway and HTTPRoute troubleshooting](https://opendatahub-io.github.io/models-as-a-service/dev/install/troubleshooting/) and [gateway topology](https://opendatahub-io.github.io/models-as-a-service/latest/configuration-and-management/gateway-patterns/)
- [MaaS infrastructure namespace migration](https://opendatahub-io.github.io/models-as-a-service/dev/configuration-and-management/infra-namespace-migration/) and [database configuration](https://opendatahub-io.github.io/models-as-a-service/dev/install/maas-setup/)
- [OpenShift AI 3.6 field notes](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/upgrade/post-upgrade-troubleshooting-36/) and [gateway discovery and namespace selector cases](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/upgrade/post-upgrade-troubleshooting/)
