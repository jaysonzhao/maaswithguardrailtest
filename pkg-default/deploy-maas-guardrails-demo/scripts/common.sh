#!/usr/bin/env bash
# Shared settings. Override these through environment variables.
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ASSETS="$DIR/assets"
TENANT=${TENANT:-models-as-a-service}
MGMT_NS=${MGMT_NS:-ai-tenants}
MODEL_NS=${MODEL_NS:-oss-${TENANT}}
REUSE_MODEL=${REUSE_MODEL:-0}
if [[ "$REUSE_MODEL" == 1 ]]; then
  SA_NS=${SA_NS:-oss-${TENANT}}
else
  SA_NS=${SA_NS:-$MODEL_NS}
fi
APPS_NS=${APPS_NS:-redhat-ods-applications}
DEFAULT_INFRA=${DEFAULT_INFRA:-redhat-ai-gateway-infra}
GW_NS=${GW_NS:-openshift-ingress}
DSC=${DSC:-default-dsc}
PII_MODE=${PII_MODE:-both}
REF=${MODEL_REF:-gpt-oss-20b}
MODEL_URI=${MODEL_URI:-oci://registry.redhat.io/rhelai1/modelcar-gpt-oss-20b:1.5}
OWNER=maas-oss-demo
AIT=aitenants.maas.opendatahub.io
MTC=maastenantconfigs.maas.opendatahub.io
MR=maasmodelrefs.maas.opendatahub.io
SUB=maassubscriptions.maas.opendatahub.io
AUTH=maasauthpolicies.maas.opendatahub.io
LLM=llminferenceservices.serving.kserve.io
NEMO=nemoguardrails.trustyai.opendatahub.io
RAIL=aiguardrails.aigateway.opendatahub.io
GATE=gateways.gateway.networking.k8s.io
fail() { printf 'ERROR  %s\n' "$*" >&2; exit 1; }
note() { printf '%s\n' "$*" >&2; }
dns_label() {
  [[ "$1" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ && ${#1} -le 63 ]] || fail "Invalid DNS label $1"
}
[[ "$REUSE_MODEL" == 0 || "$REUSE_MODEL" == 1 ]] || fail "Use REUSE_MODEL=1 or 0"
for v in "$REF" "$SA_NS" "$TENANT" "$MODEL_NS" "$MGMT_NS" "$APPS_NS" "$DEFAULT_INFRA" "$GW_NS" "$DSC"; do dns_label "$v"; done
[[ ${#TENANT} -le 41 ]] || fail "Use a tenant name of 41 characters or fewer"
[[ "$MODEL_URI" =~ ^(oci|hf|pvc)://[a-zA-Z0-9_./:@-]+$ ]] || fail "Invalid model storage URI"
case "$PII_MODE" in
  both) PHASES='[Input, Output]' ;;
  input) PHASES='[Input]' ;;
  *) fail "Use PII_MODE=both or PII_MODE=input" ;;
esac

# Derive the HTTPS authority only from the selected tenant gateway. Never reuse an
# unrelated endpoint from the first model returned by a list operation.
discover_tenant() {
  local obj gate listeners chosen
  obj=$(oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json) || fail "Cannot read AITenant $TENANT"
  TENANT_NS=$(jq -er '.status.tenantNamespace | strings | select(length>0)' <<<"$obj") || fail "No tenant namespace yet"
  dns_label "$TENANT_NS"
  if [[ $TENANT == models-as-a-service && $TENANT_NS != models-as-a-service ]]; then
    fail "Unexpected namespace for the default tenant: $TENANT_NS"
  fi
  GW=$(jq -er '.status.gatewayRef.name // .spec.gateway.name // .metadata.name' <<<"$obj")
  GW_NS=$(jq -r --arg ns "$GW_NS" '.status.gatewayRef.namespace // $ns' <<<"$obj")
  dns_label "$GW"; dns_label "$GW_NS"
  gate=$(oc get "$GATE" "$GW" -n "$GW_NS" -o json) || fail "Cannot read tenant gateway"
  listeners=$(jq -c '[.spec.listeners[] | select(.protocol=="HTTPS" and .port==443) | .hostname // "" ]|unique' <<<"$gate")
  chosen=${MAAS_HOST:-}
  if [[ -z "$chosen" ]]; then
    chosen=$(jq -er 'if length==1 then .[0] else empty end' <<<"$listeners") || fail "Set MAAS_HOST to one of the tenant HTTPS hostnames"
  fi
  [[ "$chosen" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z0-9-]+$ ]] || fail "Require a concrete tenant HTTPS hostname on port 443"
  jq -e --arg host "$chosen" 'index($host)!=null' <<<"$listeners" >/dev/null || fail "MAAS_HOST must match a tenant HTTPS listener"
  HOST=$chosen
  MAAS_URL=https://$HOST
}
