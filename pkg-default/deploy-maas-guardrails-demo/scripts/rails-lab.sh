#!/usr/bin/env bash
# Live walkthrough for the existing isolated installation only.
set +x
set -euo pipefail
umask 077
if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
  echo 'Use Bash 4.4 or newer. On macOS use Homebrew Bash or an OpenShift web terminal.' >&2
  exit 2
fi
case "${1:-all}" in
  check|all|auth|safe|pii|injection) ;;
  *) echo 'Usage: bash scripts/rails-lab.sh [check|all|auth|safe|pii|injection]' >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || exit 2
export TENANT=rails-lab MGMT_NS=ai-tenants MODEL_NS=oss-rails-lab SA_NS=oss-rails-lab
export MODEL_REF=gpt-oss-20b REUSE_MODEL=0 GW_NS=openshift-ingress
unset MAAS_HOST MODEL_ID MODEL_URI PII_MODE
if [[ -n ${LAB_HOST:-} ]]; then export MAAS_HOST=$LAB_HOST; fi
here=$(cd "$(dirname "$0")" && pwd)
source "$here/common.sh"
echo "Checking real policies in $TENANT. Default-tenant preview resources will not be used."
bash "$here/preflight.sh"
discover_tenant
[[ "$TENANT_NS" == ai-tenant-rails-lab && "$GW" != maas-default-gateway ]] || fail 'Expected the isolated tenant namespace and Gateway'
oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json | jq -e '
  (.spec.guardrails|length)==1 and .spec.guardrails[0].ref.name=="oss-checks" and
  .spec.guardrails[0].checks==["pii"]' >/dev/null || fail 'Expected only the tenant PII binding'
oc get "$MTC" default-tenant -n "$TENANT_NS" -o json | jq -e '
  (.spec.guardrails//[])==[]' >/dev/null || fail 'Unexpected tenant-config checks'
oc get "$MR" "$REF" -n "$MODEL_NS" -o json | jq -e --arg t "$TENANT" '
  .status.resolvedTenantRef==$t and .status.phase=="Ready" and .spec.modelRef.kind=="LLMInferenceService" and
  .spec.modelRef.name=="gpt-oss-20b"' >/dev/null || fail 'Expected the Ready rails-lab GPT-OSS-20B model'
oc get "$NEMO" oss-nemo -n "$TENANT_NS" -o json | jq -e '
  .spec.aiGatewayMode==true and
  (.status.phase=="Ready" or (any(.status.conditions[]?;.type=="DeploymentReady" and .status=="True") and
  any(.status.conditions[]?;.type=="ReconcileComplete" and .status=="True")))' >/dev/null || fail 'NeMo is not ready in rails-lab'
phases=$(oc get "$RAIL" oss-checks -n "$TENANT_NS" -o json | jq -er '
  select(.spec.provider.nemo.ref.name=="oss-nemo" and any(.status.conditions[]?;.type=="Accepted" and .status=="True") and
    any(.spec.checks[]?;.name=="prompt-injection" and .configId=="default-injection" and .phases==["Input"])) |
  .spec.checks[]|select(.name=="pii" and .configId=="default-pii" and (.phases|index("Input"))!=null)|.phases|join(",")') ||
  fail 'Expected accepted PII and injection checks'
for sub in oss-pii-only oss-protected; do
  oc get "$SUB" "$sub" -n "$TENANT_NS" -o json | jq -e --arg s "$sub" --arg ns "$MODEL_NS" --arg m "$REF" '
    .status.phase=="Active" and .spec.owner.users==["system:serviceaccount:"+$ns+":"+$s] and
    (.spec.owner.groups//[])==[] and (.spec.guardrails//[])==[] and
    (.spec.modelRefs|length)==1 and (.spec.modelRefs[0] |
    .namespace==$ns and .name==$m and ((.guardrails//[])==
      (if $s=="oss-protected" then [{ref:{name:"oss-checks"},checks:["prompt-injection"]}] else [] end)))' \
    >/dev/null || fail "Unexpected access, checks or status on $sub"
done
oc get "$AUTH" oss-demo-access -n "$TENANT_NS" -o json | jq -e --arg ns "$MODEL_NS" --arg m "$REF" '
  .status.phase=="Active" and (.spec.subjects.groups//[])==[] and
  ((.spec.subjects.users//[])|sort)==(["oss-pii-only","oss-protected"]|map("system:serviceaccount:"+$ns+":"+.)) and
  any(.spec.modelRefs[]?; .namespace==$ns and .name==$m)' >/dev/null || fail 'Expected active authorization for both demo accounts'
echo "Verified configuration  $MAAS_URL  PII=$phases  protected subscription also checks injection on input"
if [[ ${1:-all} == check ]]; then exit 0; fi
export MAAS_HOST=$HOST
exec bash "$here/demo.sh" "${1:-all}"
