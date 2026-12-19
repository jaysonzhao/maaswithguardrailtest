#!/usr/bin/env bash
# Standalone read-only conflict check. 0 = clear, 3 = conflict, 2 = incomplete.
set +x
set -euo pipefail
umask 077
if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
  echo 'Use Bash 4.4 or newer. On macOS use Homebrew Bash or an OpenShift web terminal.' >&2
  exit 2
fi
trap 'echo "STOP  Could not verify the complete inventory. No changes made." >&2; exit 2' ERR
stop() { printf 'STOP  %s\n' "$*" >&2; exit 2; }
[[ $# -eq 0 ]] || stop 'Set TENANT via the environment. This script has no arguments.'
for tool in oc jq; do command -v "$tool" >/dev/null || stop "Missing $tool"; done
target=${TENANT:-models-as-a-service}
mgmt=${MGMT_NS:-ai-tenants}
label() { [[ $1 =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ && ${#1} -le 63 ]] || stop "Invalid resource name"; }
label "$target"; label "$mgmt"
at=$(oc get aitenants.maas.opendatahub.io "$target" -n "$mgmt" -o json) || stop "Cannot inspect AITenant $target"
ns=$(jq -er '.status.tenantNamespace | strings | select(length>0)' <<<"$at") || stop "Tenant namespace unresolved"
gw=$(jq -er '.status.gatewayRef.name | strings | select(length>0)' <<<"$at") || stop "Tenant Gateway unresolved"
gn=$(jq -er '.status.gatewayRef.namespace | strings | select(length>0)' <<<"$at") || stop "Gateway namespace unresolved"
label "$ns"; label "$gw"; label "$gn"
[[ $target != models-as-a-service || $ns == models-as-a-service ]] || stop "Unexpected default tenant namespace"
printf 'READ ONLY  tenant=%s  namespace=%s  gateway=%s/%s\n' "$target" "$ns" "$gn" "$gw"
# Only keep fields required to determine scope. Never read provider Secrets.
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
inventory() {
  local api=$1 out=$2 projection=$3
  shift 3
  oc get "$api" "$@" -o json | jq -ces '
    if length!=1 or (.[0].items|type)!="array" or ((.[0].metadata.continue//"")!="") then
      error("inventory incomplete")
    else .[0].items | map(
      if (.metadata.name|type)!="string" or (.metadata.namespace|type)!="string" then error("malformed resource") else
       {ns:.metadata.namespace, name:.metadata.name} + ('"$projection"') end)
    end' >"$tmp/$out" || stop "Cannot read complete $api inventory"
}
for group in inference maas; do
  api=externalmodels.$group.opendatahub.io
  installed=$(oc get crd "$api" --ignore-not-found -o name) || stop "Cannot inspect CRD $api"
  if [[ -z $installed ]]; then
    printf 'Absent CRD  %s\n' "$api"
    printf '[]\n' >"$tmp/$group"
  else
    inventory "$api" "$group" '{g:(.spec.gatewayRefs//[]), phase:.status.phase}' -A
    printf 'Inspected  %s  count=%s\n' "$api" "$(jq length "$tmp/$group")"
  fi
done
inventory maasmodelrefs.maas.opendatahub.io refs \
  '{kind:.spec.modelRef.kind,backend:.spec.modelRef.name,want:.spec.tenantRef,got:.status.resolvedTenantRef,phase:.status.phase}' -A
inventory maassubscriptions.maas.opendatahub.io subs '{refs:[.spec.modelRefs[]?|{namespace,name}]}' -n "$ns"
inventory maasauthpolicies.maas.opendatahub.io auth '{refs:[.spec.modelRefs[]?|{namespace,name}]}' -n "$ns"
oc get maastenantconfigs.maas.opendatahub.io default-tenant -n "$ns" -o json |
  jq -er 'if type!="object" then error("malformed configuration") else
    "API translation=\(.spec.apiTranslation.enabled//false)  tenant-config guardrails=\((.spec.guardrails//[])|length)" end' ||
  stop "Cannot inspect MaasTenantConfig"
jq -r '"AITenant guardrails=\((.spec.guardrails//[])|length)"' <<<"$at"
jq -ers --arg t "$target" --arg g "$gw" --arg gn "$gn" '
  def id: .ns+"/"+.name;
  def extkey: .namespace+"/"+.name;
  def scope: (.got//.want//"");
  .[0] as $current | .[1] as $old | .[2] as $refs | .[3] as $subs | .[4] as $auth |
  [($subs+$auth)[]|.refs[]|extkey] as $used |
  [ ($current+$old)[] |
    if (.g|type)!="array" or any(.g[]; (.name|type)!="string" or .name=="") then
      error("unverified gateway reference on "+id)
    elif ((.g|length)==0 and $t=="models-as-a-service") or
         any(.g[]; .name==$g and ((.namespace//"")=="" or .namespace==$gn))
    then id else empty end ]|unique as $direct |
  [ $refs[] | select(.kind=="ExternalModel") | . as $r |
    select(.want==$t or .got==$t or scope=="" or
           ((.want//"")!="" and (.got//"")!="" and .want!=.got) or
           ($used|index($r|id))!=null or ($direct|index($r.ns+"/"+($r.backend//"")))!=null) |
    id ] | unique as $bad |
  if any($refs[]; (.kind//"")=="" or (.backend//"")=="") then error("incomplete model reference") else
  {
    count:($subs|length), direct:$direct, refs:$bad,
    plans:([$subs[]|select(any(.refs[]; . as $m | ($bad|index($m|extkey))!=null))|.name]|unique),
    models:[$refs[]| . as $r |select(.kind!="ExternalModel" and
        (scope==$t or ($used|index($r|id))!=null))|id+" "+(.phase//"unknown")]
  } end' "$tmp/inference" "$tmp/maas" "$tmp/refs" "$tmp/subs" "$tmp/auth" >"$tmp/report" ||
  stop 'Ambiguous routing or incomplete resource data'
jq -r '"Tenant subscriptions=\(.count)", (.models[]|"Model  "+.),
       (.direct[]|"BLOCK  ExternalModel  "+.), (.refs[]|"BLOCK  ExternalModel reference  "+.),
       (.plans[]|"Affected subscription  "+.)' "$tmp/report"
if jq -e '(.direct+.refs)|length>0' "$tmp/report" >/dev/null; then
  printf 'CONFLICT  Do not attach AIGuardrail at any MaaS scope in %s on OpenShift AI 3.6. Review routing and unresolved external references.\n' "$target" >&2
  exit 3
fi
echo 'CLEAR  No external model conflict identified. This does not verify model readiness or policy compatibility.'
