#!/usr/bin/env bash
# Switch capacity between the two existing model services. No model creation or deletion.
set +x
set -euo pipefail
umask 077
if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
  echo 'Use Bash 4.4 or newer, for example Homebrew Bash on macOS.' >&2; exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
source "$here/common.sh"
lab=oss-rails-lab
action=${1:-plan}
[[ $# -le 1 ]] || exit 2
case $action in
  plan|stop|switch|verify|smoke) ;;
  *) fail "Usage: bash scripts/switch.sh [plan|stop|switch|verify|smoke]" ;;
esac
for tool in oc jq; do command -v "$tool" >/dev/null || fail "Missing $tool"; done
for limit in "${STOP_TIMEOUT:-600}" "${READY_TIMEOUT:-1800}"; do
  [[ $limit =~ ^[1-9][0-9]{0,4}$ ]] || fail 'Timeouts must be positive integer seconds'
done
server=$(oc whoami --show-server)
user=$(oc whoami)
note "Server $server  User $user  Old $lab/$REF  Target $MODEL_NS/$REF ($TENANT)"
rc=0
"$BASH" "$here/preflight.sh" || rc=$?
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
