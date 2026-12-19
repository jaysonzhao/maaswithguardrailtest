#!/usr/bin/env bash
# Switch capacity between the two existing model services. No model creation or deletion.
set +x
set -euo pipefail
umask 077
if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
  echo 'Use Bash 4.4 or newer, for example Homebrew Bash on macOS.' >&2; exit 2
fi
# This kit targets an existing backend. Ignore old lab overrides.
export TENANT=models-as-a-service MGMT_NS=ai-tenants MODEL_NS=llm REUSE_MODEL=1
export MODEL_REF=gpt-oss-20b SA_NS=oss-models-as-a-service GW_NS=openshift-ingress
unset MODEL_ID LAB_HOST MAAS_HOST
if [[ -n ${DEFAULT_HOST:-} ]]; then export MAAS_HOST=$DEFAULT_HOST; fi
APPS_NS=${APPS_NS:-redhat-ods-applications}
DEFAULT_INFRA=${DEFAULT_INFRA:-redhat-ai-gateway-infra}
DSC=${DSC:-default-dsc}
PII_MODE=${PII_MODE:-input}
REF=$MODEL_REF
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
for v in "$REF" "$SA_NS" "$TENANT" "$MODEL_NS" "$MGMT_NS" "$APPS_NS" "$DEFAULT_INFRA" "$GW_NS" "$DSC"; do dns_label "$v"; done
[[ ${#TENANT} -le 41 ]] || fail "Use a tenant name of 41 characters or fewer"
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
  [[ $GW == maas-default-gateway && $GW_NS == openshift-ingress ]] ||
    fail "Expected the operator default Gateway openshift-ingress/maas-default-gateway"
  gate=$(oc get "$GATE" "$GW" -n "$GW_NS" -o json) || fail "Cannot read tenant gateway"
  listeners=$(jq -c '[.spec.listeners[] | select(.protocol=="HTTPS" and .port==443) | .hostname // "" ]|unique' <<<"$gate")
  chosen=${MAAS_HOST:-}
  if [[ -z "$chosen" ]]; then
    chosen=$(jq -er 'if length==1 then .[0] else empty end' <<<"$listeners") || fail "Set DEFAULT_HOST to one of the tenant HTTPS hostnames"
  fi
  [[ "$chosen" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z0-9-]+$ ]] || fail "Require a concrete tenant HTTPS hostname on port 443"
  jq -e --arg host "$chosen" 'index($host)!=null' <<<"$listeners" >/dev/null || fail "DEFAULT_HOST must match a tenant HTTPS listener"
  HOST=$chosen
  MAAS_URL=https://$HOST
}
lab=oss-rails-lab
action=${1:-plan}
[[ $# -le 1 ]] || exit 2
case $action in
  plan|stop|switch|verify|smoke) ;;
  *) fail "Usage: bash gpt-oss-default-switch.sh [plan|stop|switch|verify|smoke]" ;;
esac
for tool in oc jq; do command -v "$tool" >/dev/null || fail "Missing $tool"; done
for limit in "${STOP_TIMEOUT:-600}" "${READY_TIMEOUT:-1800}"; do
  [[ $limit =~ ^[1-9][0-9]{0,4}$ ]] || fail 'Timeouts must be positive integer seconds'
done
server=$(oc whoami --show-server)
user=$(oc whoami)
note "Server $server  User $user  Old $lab/$REF  Target $MODEL_NS/$REF ($TENANT)"
rc=0
"$BASH" -s <<'END_READ_ONLY' || rc=$?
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
[[ $# -eq 0 ]] || stop 'This read-only default-tenant script has no arguments.'
for tool in oc jq; do command -v "$tool" >/dev/null || stop "Missing $tool"; done
target=models-as-a-service
mgmt=ai-tenants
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
END_READ_ONLY
case $rc in
  0) ;;
  3) note 'Native guardrail changes are blocked. Model switching and a benign smoke test do not attach any guardrails.' ;;
  *) fail "Incomplete routing inventory. No switch performed." ;;
esac

lab_uid= target_uid= lab_mr_uid= target_mr_uid=
# Fail on any stale identity or redirected reference. A Pending target may need the lab GPU.
pair() {
  local ns=$1 tenant=$2 original=$3 original_ref=$4
  obj=$(oc get "$LLM" "$REF" -n "$ns" -o json)
  link=$(oc get "$MR" "$REF" -n "$ns" -o json)
  jq -e --arg n "$REF" --arg ns "$ns" --arg uid "$original" '
    .metadata.name==$n and .metadata.namespace==$ns and .metadata.deletionTimestamp==null and
    ($uid=="" or .metadata.uid==$uid) and
    ((.metadata.annotations["serving.kserve.io/stop"]//"false")|IN("false","true"))' \
    <<<"$obj" >/dev/null || fail "Missing, replaced or deleting service $ns/$REF"
  jq -e --arg n "$REF" --arg ns "$ns" --arg uid "$original_ref" --arg t "$tenant" '
    .metadata.name==$n and .metadata.namespace==$ns and .metadata.deletionTimestamp==null and
    ($uid=="" or .metadata.uid==$uid) and .spec.modelRef.name==$n and
    .spec.modelRef.kind=="LLMInferenceService" and (.spec.tenantRef//$t)==$t and
    (.status.resolvedTenantRef//.spec.tenantRef)==$t' <<<"$link" >/dev/null ||
    fail "Cannot verify $ns/$REF as the local $tenant model. Inspect the reference before switching."
}
target_pair() {
  pair "$MODEL_NS" "$TENANT" "$target_uid" "$target_mr_uid"
  target_uid=$(jq -r '.metadata.uid//""' <<<"$obj")
  target_mr_uid=$(jq -r '.metadata.uid//""' <<<"$link")
  target_obj=$obj
  target_link=$link
}
lab_pair() {
  pair "$lab" rails-lab "$lab_uid" "$lab_mr_uid"
  lab_uid=$(jq -r '.metadata.uid//""' <<<"$obj")
  lab_mr_uid=$(jq -r '.metadata.uid//""' <<<"$link")
  lab_obj=$obj
}
is_paused() { jq -e '.metadata.annotations["serving.kserve.io/stop"]=="true"' <<<"$1" >/dev/null; }
target_ready() {
  jq -e '.metadata.annotations["serving.kserve.io/stop"]!="true" and
     any(.status.conditions[]?; .type=="Ready" and .status=="True")' <<<"$target_obj" >/dev/null &&
  jq -e --arg t "$TENANT" '.status.resolvedTenantRef==$t and .status.phase=="Ready" and
    ((.status.endpoint//"")|length)>0' <<<"$target_link" >/dev/null
}
target_summary() {
  jq -r '"Serving llm/gpt-oss-20b  stop=\(.metadata.annotations["serving.kserve.io/stop"]//"false")",
    (.status.conditions[]?|select(.type=="Ready" or .type=="WorkloadReady")| "  \(.type)=\(.status)  \(.reason//"")")' <<<"$target_obj"
  jq -r '"MaaSModelRef llm/gpt-oss-20b  phase=\(.status.phase//"unknown")  tenant=\(.status.resolvedTenantRef//"unresolved")"' <<<"$target_link"
}
gpu_pods() {
  oc get pods -n "$lab" -o json | jq -cer '
    if (.items|type)!="array" or (.metadata.continue//"")!="" then error("incomplete pod list") else
    [.items[] | select(.status.phase!="Succeeded" and .status.phase!="Failed") |
     select(any((.spec.containers[]?,.spec.initContainers[]?) |
      ((.resources.requests//{})+(.resources.limits//{}))|to_entries[];
       (.key|test("(^|/)(gpu|mig-.+)$")) and (.value|tostring)!="0")) |
     .metadata.name] end'
}
patch_stop() {
  local ns=$1 state=$2 data=$3 dry=$4 patch
  [[ "$ns $state" == "$lab stop" || "$ns $state" == "$MODEL_NS start" ]] || fail 'Unexpected operation'
  patch=$(jq -ce --arg action "$state" '
    .metadata as $m | select(($m.uid|length)>0 and ($m.resourceVersion|length)>0) |
    [{op:"test",path:"/metadata/uid",value:$m.uid},
     {op:"test",path:"/metadata/resourceVersion",value:$m.resourceVersion},
     (if $action=="start" then
        {op:"remove",path:"/metadata/annotations/serving.kserve.io~1stop"}
      elif $m.annotations==null then
        {op:"add",path:"/metadata/annotations",value:{"serving.kserve.io/stop":"true"}}
      else {op:"add",path:"/metadata/annotations/serving.kserve.io~1stop",value:"true"} end)]' <<<"$data") ||
    fail "Cannot verify UID and resource version for $ns/$REF"
  oc patch "$LLM" "$REF" -n "$ns" --type=json -p "$patch" --dry-run=server >/dev/null
  if [[ $dry == no ]]; then
    oc patch "$LLM" "$REF" -n "$ns" --type=json -p "$patch"
  fi
}
lab_stopped() {
  [[ $pods == '[]' ]] && jq -e '
    .metadata.annotations["serving.kserve.io/stop"]=="true" and
    any(.status.conditions[]?;.reason=="Stopped") and
    (any(.status.conditions[]?;.type=="Ready" and .status=="True")|not)' <<<"$lab_obj" >/dev/null
}
wait_lab() {
  local deadline=$((SECONDS+${STOP_TIMEOUT:-600}))
  while :; do
    lab_pair
    pods=$(gpu_pods)
    if lab_stopped; then note "Verified KServe Stopped and no active GPU pods in $lab"; return; fi
    if ((SECONDS >= deadline)); then
      fail "Lab stop not confirmed. Active GPU pods $pods. Inspect the lab service conditions. No pods will be forcibly deleted."
    fi
    sleep 5
  done
}
smoke() {
  local key listing id reply body
  local -a flags=(-q --proto '=https' -fsS --connect-timeout 10 --max-time 120)
  command -v curl >/dev/null || fail 'Missing curl'
  discover_tenant
  if [[ -n ${CA_BUNDLE:-} ]]; then [[ -r $CA_BUNDLE ]] || fail 'Unreadable CA bundle'; flags+=(--cacert "$CA_BUNDLE"); fi
  note "Testing only $MAAS_URL with an existing default-tenant key. No key will be minted or revoked."
  if [[ -n ${DEFAULT_KEY_FILE:-} ]]; then
    [[ -f $DEFAULT_KEY_FILE && -r $DEFAULT_KEY_FILE ]] || fail "Unreadable DEFAULT_KEY_FILE"
    key=$(<"$DEFAULT_KEY_FILE")
  else
    [[ -t 0 ]] || fail 'Use a terminal or a private DEFAULT_KEY_FILE'
    read -r -s -p 'Existing GPT-OSS subscription API key  ' key
    printf '\n' >&2
  fi
  [[ -n $key && $key != *[[:space:]]* ]] || fail 'Invalid single-line key'
  listing=$(printf 'Authorization: Bearer %s\n' "$key" | curl "${flags[@]}" -H @- "$MAAS_URL/maas-api/v1/models") ||
    fail "Model discovery failed. Check TLS and access to gpt-oss-20b-free or gpt-oss-20b-premium."
  id=$(jq -er '[.data[] | select(.ready==true and (.id=="publishers/llm/models/gpt-oss-20b" or .id=="gpt-oss-20b")) | .id] |
    unique | select(length==1) | .[0]' <<<"$listing") || fail 'This key cannot resolve one Ready GPT-OSS-20B model'
  body=$(jq -cn --arg id "$id" '{model:$id,stream:false,temperature:0,max_tokens:512,
    messages:[{role:"user",content:"Reply with just the word HELLO."}]}')
  reply=$(printf 'Authorization: Bearer %s\n' "$key" | curl "${flags[@]}" -H @- -H 'Content-Type: application/json' \
    --data-binary "$body" "$MAAS_URL/v1/chat/completions") || fail 'Inference request failed'
  unset key
  jq -ea 'select(.error==null)|.choices[0].message.content|strings|select(test("\\S"))|.[:160]' <<<"$reply" ||
    fail "Expected a nonempty completion"
  note "PASS  $id served through the default Gateway. This tests inference only."
}

if [[ $action != stop ]]; then
  discover_tenant
  target_pair
  target_summary
  if [[ $action == switch ]]; then
    [[ -n $target_uid ]] || fail 'Missing target identity'
    if is_paused "$target_obj"; then patch_stop "$MODEL_NS" start "$target_obj" yes; fi
  fi
fi
namespace=$(oc get namespace "$lab" --ignore-not-found -o name)
if [[ -n $namespace ]]; then
  existing=$(oc get "$LLM" "$REF" -n "$lab" --ignore-not-found -o json)
  pods=$(gpu_pods)
  note "Current GPU pods in $lab  $pods"
  if [[ -n "$existing" ]]; then
    lab_pair
    if lab_stopped; then
      note 'Lab model already stopped. No active GPU pods in oss-rails-lab.'
    else
      case $action in
        plan) note "Will stop $lab/$REF and wait for its GPU pods to drain." ;;
        stop|switch)
          if ! is_paused "$lab_obj"; then patch_stop "$lab" stop "$lab_obj" no; fi
          wait_lab ;;
        *) fail "The lab instance is still active or stopping. Run switch first." ;;
      esac
    fi
  else
    [[ $pods == '[]' ]] || fail 'Lab service is absent but the namespace still has active GPU pods'
    note 'No lab GPT-OSS service or GPU pods found.'
  fi
else
  note "Namespace $lab is absent. No lab model to stop."
fi
case $action in
  plan) note "No changes made. The switch will resume the default model only if its stop annotation is true."; exit 0 ;;
  stop) exit 0 ;;
  switch)
    target_pair
    if is_paused "$target_obj"; then patch_stop "$MODEL_NS" start "$target_obj" no; fi
    deadline=$((SECONDS+${READY_TIMEOUT:-1800}))
    while :; do
      target_pair
      if target_ready; then break; fi
      if ((SECONDS>=deadline)); then
        target_summary
        fail "Default model still unavailable. Inspect llm pod events, quota, routing and GPU scheduling. No lab restart or duplicate deployment."
      fi
      sleep 10
    done
    if [[ -n "$lab_uid" ]]; then
      lab_pair; pods=$(gpu_pods); lab_stopped || fail 'Lab model restarted while waiting. Inspect its reconciler.'
    fi ;;
  verify|smoke) target_ready || fail "Default GPT-OSS or its MaaSModelRef is not Ready" ;;
esac
note "Verified $MODEL_NS/$REF Ready on $TENANT. No guardrail changes made by this operation."
if [[ $action == smoke ]]; then smoke; fi
