# Prepare or verify OpenShift AI 3.6

Use the current OpenShift login. Run the workload and client from the same shell or export the same tenant and project variables again. For a working MaaS platform start with `bash scripts/maas.sh check` and skip bootstrap. Use [the 3.6 installation and enablement references](sources.md) to confirm the supported operator combinations.

## Base dependencies

Use OpenShift 4.19.9 or newer within the supported OpenShift AI matrix, an installed 3.6.x DataScienceCluster, KServe with llm-d and its authentication dependencies, and Red Hat Connectivity Link (RHCL) 1.5.1 or later. This workflow targets the standard OpenShift Gateway controller and namespace layout. It does not install OpenShift, GPU drivers, RHOAI or RHCL. Confirm access to registry.redhat.io, cluster ingress certificates and PostgreSQL 14 or later. Use an administrator context with permission to inspect all model references, deploy resources and create service account tokens.

```bash
oc get clusterversion version
oc get dsc
oc get csv -n openshift-operators -l '!olm.copiedFrom'
oc get kuadrantcontrolplane default
oc get kuadrant -A
oc get gatewayclass.gateway.networking.k8s.io
oc get gateway.gateway.networking.k8s.io -A
oc get ns openshift-user-workload-monitoring
oc get cm cluster-monitoring-config -n openshift-monitoring -o jsonpath='{.data.config\.yaml}'
oc get pods -n openshift-user-workload-monitoring
```

Enable user workload monitoring through the existing `cluster-monitoring-config` configuration if necessary. Preserve other settings in `data.config.yaml` and set the top-level YAML value `enableUserWorkload: true`. Review the resulting monitoring pods. The namespace check in the script is only a preliminary signal.

If the default GatewayClass is absent, create it only on a cluster with the OpenShift Gateway controller enabled. If there is no Kuadrant instance, install RHCL from OperatorHub into `openshift-operators` and create one instance. Reuse any existing instance. Do not deploy a second copy for a different gateway.

```bash
# For a missing GatewayClass only
oc create -f - <<'YAML'
apiVersion: gateway.networking.k8s.io/v1
kind: GatewayClass
metadata:
  name: openshift-default
spec:
  controllerName: openshift.io/gateway-controller/v1
YAML
oc wait gatewayclass.gateway.networking.k8s.io/openshift-default --for=condition=Accepted --timeout=5m

# For a first Kuadrant instance only. Use the installed storage API version.
kuadrant_ns=$(oc get ns kuadrant-system --ignore-not-found -o name) && { [[ -n "$kuadrant_ns" ]] || oc create ns kuadrant-system; }
KVER=$(oc get crd kuadrants.kuadrant.io -o json | jq -er '.spec.versions[]|select(.served and .storage)|.name')
oc create -f - <<YAML
apiVersion: kuadrant.io/$KVER
kind: Kuadrant
metadata:
  name: kuadrant
  namespace: kuadrant-system
spec: {}
YAML
oc wait kuadrant/kuadrant -n kuadrant-system --for=condition=Ready --timeout=5m
```

A `MissingDependency` condition needs attention even if the Gateway is programmed. Verify the dependencies, then follow Red Hat's RHCL recovery procedure. Do not treat an unprotected inference endpoint as ready.

## Authorino TLS

Before changing the shared listener, inventory all AuthPolicy gateways, including MCP. Every consumer must also be configured to use TLS. Coordinate that migration with the platform owner. Skip these commands when the listener, serving certificate and trust are already correct.

```bash
oc get authpolicy -A
oc get authorino authorino -n kuadrant-system -o jsonpath='{.spec.listener.tls}{"\n"}'
oc annotate svc authorino-authorino-authorization -n kuadrant-system \
  service.beta.openshift.io/serving-cert-secret-name=authorino-server-cert --overwrite
oc wait --for=create secret/authorino-server-cert -n kuadrant-system --timeout=120s
oc patch authorino authorino -n kuadrant-system --type=merge \
  -p '{"spec":{"listener":{"tls":{"enabled":true,"certSecretRef":{"name":"authorino-server-cert"}}}}}'
oc set env deployment/authorino -n kuadrant-system \
  SSL_CERT_FILE=/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt \
  REQUESTS_CA_BUNDLE=/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt
oc rollout status deployment/authorino -n kuadrant-system --timeout=5m
oc exec -n kuadrant-system deploy/authorino -- ls -l /var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt
```

For a pre-existing MaaS Gateway verify `opendatahub.io/managed=false`, `security.opendatahub.io/authorino-tls-bootstrap=true`, a TLS listener for the expected host on port 443 and a compatible namespace selector. The script preserves an existing unowned gateway. Configure missing annotations only on a gateway dedicated to MaaS. Check the Authorino TLS EnvoyFilter and HTTPRoute status.

## Database and base deployment

Provide a reachable PostgreSQL 14+ database and user with the rights to run MaaS schema migrations. Store a TLS connection URI in `maas-db-config`, key `DB_CONNECTION_URL`, in the infrastructure namespace. The default is `redhat-ai-gateway-infra`. For an existing cluster resolve `oc get maastenantconfig default-tenant -n models-as-a-service -o jsonpath='{.status.infraNamespace}'`. Never display or overwrite existing database credentials. The script preserves a pre-existing Secret.

For a fresh deployment with no Secret, pass an administrator-provided URI using a protected file. Use percent-encoded credentials, the database DNS name, and a valid CA for verify-full. Use a URI of the form `postgresql://USER:PASSWORD@DB_HOST:5432/DB_NAME?sslmode=verify-full`. Avoid shell history and shared storage.

```bash
(
  set -eu
  set +x
  umask 077
  DB_URL_FILE=$(mktemp)
  export DB_URL_FILE
  trap 'rm -f "$DB_URL_FILE"' EXIT
  read -r -s -p 'PostgreSQL TLS URI  ' db
  printf '\n'
  printf '%s' "$db" >"$DB_URL_FILE"
  unset db
  bash scripts/maas.sh enable
)
bash scripts/maas.sh check
```

If the Secret already exists, use `bash scripts/maas.sh enable` directly. The command checks prerequisite services, creates the default HTTPS Gateway and Route if missing, and merge-patches only the required component management states. When MaaS already reports ready, it preserves its gateway and DB and enables KServe or TrustyAI only if missing. The default AI tenant is created by the controller. An upgraded deployment using the deprecated KServe MaaS field needs the migration guidance in the 3.6 documentation.

The CLI uses an LLMInferenceService. No dashboard, OGX, MaaS portal, or vLLM dashboard deployment flag is needed for this sequence. Leave unrelated DSC components and existing Kueue settings unchanged.
