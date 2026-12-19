# Recover an OpenShift AI MaaS gateway returning wasm_fail_stream

Use this procedure for the OpenShift AI 3.6 default gateway when both the MaaS management API and inference traffic fail with Envoy HTTP 503 and the response detail `wasm_fail_stream`. Treat this as a gateway incident. Keep the default tenant, old publications, subscriptions, keys, enforcement policies and database intact during investigation.

## 1. Confirm the cause and collect the missing evidence

Use a trusted administrator terminal with Python 3.9+ and oc. From the combined package root run the following. The first two lines confirm your cluster and identity. The diagnostic writes a local text report and makes no cluster changes. It does not request an inference key or read Secrets. Its output includes resource and node names. Redact names as needed before sharing.

```bash
oc whoami --show-server
oc whoami
umask 077
bash run.sh rhcl --disk --repeat-after 60 > rhcl-status.txt
cat rhcl-status.txt
```

For the separate script, run `python3 maas-rhcl-check.py --disk --repeat-after 60`. Omit `--disk` if you lack access to node summary statistics. The second sample captures new events and recent log indicators. Interpreting early evidence takes priority over the exit code. Status 1 indicates blockers or an unsuccessful check. Status 3 indicates incomplete reads. Status 0 covers the sampled checks only. A missing or unsupported metric is unknown.

Check all of the following.

- **RHCL control plane** — match the active CSV, Deployment, manager resource limits and usage, probe configuration, node, last termination reason, age and restart count. Confirm which pod the WASM EndpointSlice selects. A readiness failure takes a pod out of normal Service traffic. A liveness failure can trigger a container restart. Exit 137 with reason `Error` alone cannot establish an out-of-memory kill. Check actual OOM events, CPU throttling, leader election, I/O stalls and API response times.
- **Storage** — compare the operator and gateway placement with nodes reporting `DiskPressure` and eviction events. Inspect free bytes and inodes across nodefs, imagefs and containerfs. Multiple views can share a filesystem. If pressure is active, recover capacity using supported node storage expansion or machine replacement and review workload ephemeral storage and log retention. Confirm image garbage collection recovers and evictions stop. Do not delete CRI-O storage manually, weaken eviction thresholds or drain several nodes together. Review any active machine config rollout before node work.
- **Operator instability** — compare both snapshots with the time of earlier probe failures. If the manager still loops, start with current and previous manager logs locally and the events for its exact pod. Check whether the issue follows the node. Review recent installation changes, manager CPU and memory, API timeouts and EnvoyFilter generation changes. Use a supported RHCL update or an operator-owner-approved change matched to the observed cause. Do not edit an OLM-managed Deployment or extend liveness timeouts blindly.
- **Data plane** — a Ready gateway can still return 503. Check all live replicas. If the operator and WASM EndpointSlices are stable but new fetches still fail, verify the remote module address and cluster configured by the active EnvoyFilter, Service selectors and target ports, network policy, mesh TLS, digest and reachability from ingress. An endpoint can be Ready while a proxy cannot reach it.
- **Other findings** — inspect the current PostgreSQL and MaaS API EndpointSlices and current API logs separately. An old connection refusal alone is insufficient reason to replace credentials. Investigate `gateway-default-deny` when Enforced is False. Compare its current status reason, target and competing policies with the intended configuration. Keep fail-closed enforcement in place. An HPA pointing to a nonexistent Deployment does not identify the live gateway.

If required, inspect unfiltered logs locally. They may contain private material.

```bash
oc -n openshift-operators get pods -o wide | grep kuadrant-operator-controller-manager
oc -n openshift-operators get csv | grep rhcl-operator
oc -n openshift-operators get endpointslices.discovery.k8s.io \
  -l kubernetes.io/service-name=kuadrant-operator-wasm -o wide
oc get mcp
oc adm top nodes
oc -n openshift-ingress get authpolicies.kuadrant.io,ratelimitpolicies.kuadrant.io
```

Use the exact active pod printed above. Inspect the manager while it is alive as well as its previous instance. Compare the pod's node with the storage report.

```bash
printf 'Active operator pod name > '
read -r OP_POD
oc -n openshift-operators describe pod "$OP_POD"
oc -n openshift-operators logs "$OP_POD" -c manager --previous --tail=150 --timestamps
oc -n openshift-operators logs "$OP_POD" -c manager --tail=150 --timestamps
oc adm top pod "$OP_POD" -n openshift-operators --containers
```

## 2. Restore the WASM source before touching gateway pods

Wait for a Succeeded CSV, stable manager readiness with no new restarts, a nonterminating Ready WASM endpoint and enough healthy node capacity for a rollout. Observe for longer than the previously failing probe cycles. Two 60-second samples are a diagnostic starting point. If the operator never stabilizes, stop here and resolve the failure with the platform team. Restarting the gateway during a WASM outage can leave every replica unable to serve traffic.

```bash
oc -n openshift-operators rollout status deployment/kuadrant-operator-controller-manager --timeout=5m
printf 'Trusted default HTTPS gateway listener hostname > '
read -r HOST
bash run.sh rhcl --gateway-host "$HOST" --repeat-after 60
bash run.sh check --gateway-host "$HOST" --backend
```

Use `--ca /path/to/ingress-ca.pem` for a private ingress CA. The rhcl check only calls the unauthenticated health endpoint over verified TLS. The separate check command uses the current OpenShift login for management verification and `--backend` uses a temporary loopback port-forward. Test as the affected user where possible. A working backend and failing gateway isolate the gateway path. Do not run database or subscription repairs for a WASM failure.

## 3. Refresh only a stale default gateway if necessary

Skip this step if traffic has recovered. When the operator and source are stable, reproduce the failed request and confirm **fresh** `wasm_fail_stream` entries from the same active pods. Old startup log lines and cumulative counters alone cannot establish a current outage. If permitted, use the proxy admin CLI to read only the WASM counters on each active replica. Some installations package a different proxy tool.

```bash
oc -n openshift-ingress get pods -o wide | grep maas-default-gateway
printf 'Live gateway pod > '
read -r PROXY
oc -n openshift-ingress logs "$PROXY" -c istio-proxy --since=2m | grep -E 'wasm_fail_stream|kuadrant-wasm-shim|remote data source'
oc -n openshift-ingress exec "$PROXY" -c istio-proxy -- pilot-agent request GET 'stats?filter=wasm.remote_load'
```

Kuadrant's upstream analysis describes proxy builds that stay Ready while returning 503 after missing the module at startup. A later retry enhancement exists upstream. Verify its presence on the installed build before relying on it.

**The following restart is an optional cluster change.** Proceed only during an approved maintenance window if a stale proxy still fails after the source has recovered. Use the Deployment owner reported for the live gateway pods. Check the ReplicaSet owner chain, gateway labels, routing, replica count, RollingUpdate strategy and available surge capacity. Do not use an HPA name as the target. If ownership is uncertain or the gateway controller disallows workload changes, use the supported controller procedure with your platform team.

```bash
printf 'Confirmed live default gateway Deployment name > '
read -r GW_DEPLOY
oc -n openshift-ingress get deployment "$GW_DEPLOY" \
  -o custom-columns='NAME:.metadata.name,OWNER:.metadata.ownerReferences[*].name,READY:.status.readyReplicas,DESIRED:.spec.replicas,STRATEGY:.spec.strategy.type,MAX_UNAVAILABLE:.spec.strategy.rollingUpdate.maxUnavailable,MAX_SURGE:.spec.strategy.rollingUpdate.maxSurge'
```

After reviewing the output, perform only the intended rolling restart. It may interrupt requests. Do not restart all ingress or operator pods.

```bash
oc -n openshift-ingress rollout restart "deployment/$GW_DEPLOY" &&
oc -n openshift-ingress rollout status "deployment/$GW_DEPLOY" --timeout=10m
```

## 4. Verify recovery before migration

- Confirm healthy WASM loads for both live proxies, no new load failures or `wasm_fail_stream` responses during repeated requests, and HTTP 200 on `/maas-api/health`.
- Run `bash run.sh check --gateway-host "$HOST" --backend` again. Confirm authenticated tenant, subscription and API-key metadata calls succeed and the affected login can reload both dashboard pages. A 401/403 may signal separate access problems. An anonymous model discovery request need not return 200.
- Review the policy reporting Enforced=False, the operator update and node capacity. Verify a legitimate authorized request and the expected denial for unauthorized access before retiring old resources.
- Recreate the migration plan with `bash run.sh plan --plan after-recovery.json`. Inspect the live lab gateway identity and ownership. Old plans are invalid after an upgrade or relevant cluster change. Only after reviewing the fresh plan, use the migration instructions with that same filename. Running `verify` before migration checks for the final configuration and can fail even when the management API has recovered.

## References

- [Envoy WASM failure policy](https://www.envoyproxy.io/docs/envoy/latest/api-v3/extensions/wasm/v3/wasm.proto)
- [Kuadrant remote module retry behavior and reproduction](https://github.com/Kuadrant/kuadrant-operator/pull/2439)
- [Kubernetes liveness and readiness probes](https://kubernetes.io/docs/concepts/workloads/pods/probes/)
- [Node pressure eviction](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/)
