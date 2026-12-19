#!/usr/bin/env bash
# OpenShift AI 3.6. Sign in through the Route or use a private port-forward.
# All writes are scoped to the lab
# and named Roles/RoleBindings. There is no model or tenant mutation path here.
set +x +v
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
ns=maas-guardrails-ui
app=guardrail-lab
tenant=models-as-a-service
a=${PLAN_A:-gpt-oss-20b-free}
b=${PLAN_B:-gpt-oss-20b-premium}
image=${UI_IMAGE:-registry.access.redhat.com/ubi9/nodejs-22-minimal:latest}
sources=${APPS_NS:-redhat-ods-applications}
nemo=nemoguardrails.trustyai.opendatahub.io
mode=${1:-help}
fail(){ printf 'Error: %s\n' "$*" >&2; exit 1; }
case "$mode" in
  check|deploy|deploy-local|deploy-console|remove-console|url|status|open|remove) ;;
  help|-h|--help) echo "Usage: bash scripts/lab.sh check|deploy|deploy-local|url|status|open|remove"; exit 0 ;;
  *) fail "Unknown command. See help." ;;
esac
[[ $# == 1 ]] || fail 'Use one command at a time.'
for x in oc jq; do command -v "$x" >/dev/null || fail "Install $x first."; done
context=$(oc config current-context)
[[ $context == "${LAB_CONTEXT:-$context}" ]] || fail "OpenShift context changed."
[[ -n $context ]] || fail 'Run oc login.'
cluster(){ oc --context "$context" "$@"; }
lab(){ cluster -n "$ns" "$@"; }
printf 'Context %s    Project %s\n' "$context" "$ns"
route_host(){
  lab get route.route.openshift.io "$app" -o json | jq -er '
    select(.metadata.labels["app.kubernetes.io/managed-by"]=="guardrail-lab"
      and .spec.tls.termination=="reencrypt" and .spec.to.name=="guardrail-lab-web"
      and .spec.port.targetPort=="https") |
    .spec.host | strings | select(length>0 and length<=253 and test("^[a-z0-9][a-z0-9.-]+[.][a-z0-9-]+$"))'
}
show_url(){
  local h
  h=$(route_host) || fail "No managed HTTPS Route. Run deploy, or use open for port-forwarding."
  printf 'https://%s/\n' "$h"
}
if [[ $mode == url ]]; then show_url; exit; fi
status(){
  lab get deployment,svc,pod
  lab get route.route.openshift.io "$app" --ignore-not-found
  lab get "$nemo" lab-nemo -o custom-columns='NAME:.metadata.name,PHASE:.status.phase,CHECKS:.spec.nemoConfigs[*].name' --ignore-not-found
  cluster -n llm get maasmodelrefs.maas.opendatahub.io gpt-oss-20b -o custom-columns='MODEL:.metadata.name,TENANT:.status.resolvedTenantRef,PHASE:.status.phase' --ignore-not-found
}
if [[ $mode == status ]]; then status; exit; fi
if [[ $mode == open ]]; then
  port=${LOCAL_PORT:-8080}
  [[ $port =~ ^[1-9][0-9]{0,4}$ && $port -le 65535 ]] || fail "Invalid local port."
  echo "Open http://127.0.0.1:$port/ and keep this terminal running."
  exec oc --context "$context" -n "$ns" port-forward --address=127.0.0.1 "service/$app" "$port:8080"
fi
roles(){ jq -cn --arg planA "$a" --arg planB "$b" --argjson policyNames "$policy_names" --argjson modelPolicyNames "$model_policy_names" -f "$root/assets/roles.jq"; }
# Check the resource label before each write.
owner(){
  local found
  found=$(cluster -n "$1" get "$2" "$3" --ignore-not-found -o json |
    jq -r 'if .metadata.labels["app.kubernetes.io/managed-by"]=="guardrail-lab" then .metadata.uid else "unowned" end') ||
    fail "Cannot check ownership of $1/$2/$3."
  [[ $found != unowned ]] || fail "Refusing to modify $1/$2/$3, which is not owned by this lab."
  printf '%s' "$found"
}
remove_one(){
  local uid
  uid=$(owner "$1" "$2" "$3")
  if [[ -n $uid ]]; then cluster -n "$1" delete "$2" "$3" --ignore-not-found --timeout=180s; fi
}
exists(){ local p; p=$(cluster get namespace "$1" --ignore-not-found -o name) || fail "Check namespace read permission for $1"; [[ -n $p ]]; }
remove_route(){
  remove_one "$ns" route.route.openshift.io "$app"
  remove_one "$ns" networkpolicy.networking.k8s.io "$app-router"
  remove_one "$ns" rolebinding.rbac.authorization.k8s.io "$app-tester"
  remove_one "$ns" role.rbac.authorization.k8s.io "$app-tester"
  remove_one "$ns" service "$app-web"
  remove_one "$ns" secret "$app-session"
}
if [[ $mode == remove-console ]];then
  if exists "$ns"; then
    deployment_uid=$(owner "$ns" deployment.apps "$app")
    if [[ -n $deployment_uid ]];then
      patch=$(lab get deployment.apps "$app" -o json | jq -ce --arg uid "$deployment_uid" -f "$root/assets/console-unmount.jq")
      if [[ $patch != '[]' ]];then
        lab patch deployment.apps "$app" --type=json -p "$patch"
        lab rollout status deployment/"$app" --timeout=5m
      fi
    fi
    remove_one "$ns" service "$app-console"
    remove_one "$ns" networkpolicy.networking.k8s.io "$app-console"
    remove_one "$ns" rolebinding.rbac.authorization.k8s.io "$app-console-tester"
    remove_one "$ns" role.rbac.authorization.k8s.io "$app-console-tester"
    remove_one "$ns" configmap "$app-plugin-dist"
  fi
  echo 'Console plugin resources removed. The base lab and any independent Route are retained.'
  exit
fi
if [[ $mode == remove ]]; then
  if exists "$ns"; then
    dist_uid=$(owner "$ns" configmap "$app-plugin-dist")
    console_uid=$(owner "$ns" service "$app-console")
    if [[ -n $dist_uid || -n $console_uid ]];then
      LAB_CONTEXT="$context" bash "$root/scripts/plugin.sh" remove
    fi
    remove_route
    remove_one "$ns" deployment.apps "$app"
    remove_one "$ns" secret "$app-keys"
    remove_one "$ns" "$nemo" lab-nemo
    for c in "$app-ca" "$app-code" "$app-gateway-ca" lab-default-pii lab-default-injection; do remove_one "$ns" configmap "$c"; done
    remove_one "$ns" service "$app"
    remove_one "$ns" networkpolicy.networking.k8s.io "$app"
    remove_one "$ns" serviceaccount "$app"
  fi
  for p in "$ns" ai-tenants "$tenant" llm; do
    if exists "$p"; then
      remove_one "$p" rolebinding.rbac.authorization.k8s.io guardrail-lab-reader
      remove_one "$p" role.rbac.authorization.k8s.io guardrail-lab-reader
    fi
  done
  echo 'Lab removed. Namespace retained. Revoke any demo API keys separately in MaaS.'
  exit
fi
for name in "$a" "$b" "$sources"; do
  [[ $name =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ && ${#name} -le 63 ]] || fail "Invalid DNS label $name"
done
[[ $a == gpt-oss-20b-free && $b == gpt-oss-20b-premium ]] || fail 'Unset PLAN_A and PLAN_B. This release uses Free (A) and Premium (B) in the default tenant.'
operator=$(cluster whoami)
printf 'Signed in as %s\n' "$operator"
t=$(cluster -n ai-tenants get aitenants.maas.opendatahub.io "$tenant" -o json)
jq -e '.status.gatewayRef.name=="maas-default-gateway" and .status.gatewayRef.namespace=="openshift-ingress" and
  ((.status.tenantNamespace//"models-as-a-service")=="models-as-a-service")' <<<"$t" >/dev/null || fail 'Unexpected default tenant gateway.'
listeners=$(cluster -n openshift-ingress get gateways.gateway.networking.k8s.io maas-default-gateway -o json |
  jq -c '[.spec.listeners[]|select(.protocol=="HTTPS" and .port==443)|.hostname//empty|select(test("^[a-zA-Z0-9][a-zA-Z0-9.-]+[.][a-zA-Z0-9-]+$"))]|unique')
host=${DEFAULT_HOST:-}
if [[ -z $host ]]; then host=$(jq -r 'if length==1 then .[0] else "" end' <<<"$listeners"); fi
jq -e --arg h "$host" 'index($h)!=null' <<<"$listeners" >/dev/null || fail "Set DEFAULT_HOST to one of the default HTTPS listener hosts in $listeners."
printf 'Gateway https://%s\n' "$host"
model_ref=$(cluster -n llm get maasmodelrefs.maas.opendatahub.io gpt-oss-20b --ignore-not-found -o json)
if [[ -n $model_ref ]]; then
  jq -r '[.metadata.namespace,.metadata.name,.spec.modelRef.kind,.status.resolvedTenantRef,.status.phase]|@tsv' <<<"$model_ref"
  jq -e '.spec.modelRef.kind=="LLMInferenceService" and .spec.modelRef.name=="gpt-oss-20b" and
    (.spec.tenantRef // "models-as-a-service")=="models-as-a-service" and
    (.status.resolvedTenantRef // "models-as-a-service")=="models-as-a-service"' <<<"$model_ref" >/dev/null ||
      fail 'Expected llm/gpt-oss-20b on the default tenant.'
else echo 'Missing llm/gpt-oss-20b. Resolve model readiness before testing.'; fi
model_policy_names=$(jq -cs -f "$root/assets/policy-names.jq" <<<"$model_ref")
tc=$(cluster -n "$tenant" get maastenantconfigs.maas.opendatahub.io default-tenant --ignore-not-found -o json)
policy_sources=$(printf '%s\n%s\n' "$t" "$tc")
echo 'Expected target in models-as-a-service: PII for both plans. Premium adds prompt injection on GPT-OSS-20B only. This installer reads policy bindings.'
for p in "$a" "$b"; do
  pl=$(cluster -n "$tenant" get maassubscriptions.maas.opendatahub.io "$p" -o json --ignore-not-found)
  if [[ -z $pl ]]; then echo "Missing $p. Direct checks are still available."
  else
    policy_sources+=$'\n'"$pl"
    jq -r '[.metadata.name,.status.phase,([.spec.modelRefs[]?|.namespace+"/"+.name]|join(","))]|@tsv' <<<"$pl"
  fi
done
policy_names=$(jq -cs -f "$root/assets/policy-names.jq" <<<"$policy_sources" | jq -c '.+["oss-checks"]|unique')
printf 'Named AIGuardrail reads for %s %s and llm %s\n' "$tenant" "$policy_names" "$model_policy_names"
versions='{}'
for crd in aitenants.maas.opendatahub.io maastenantconfigs.maas.opendatahub.io maasmodelrefs.maas.opendatahub.io maassubscriptions.maas.opendatahub.io "$nemo" aiguardrails.aigateway.opendatahub.io; do
  v=$(cluster get crd "$crd" -o json | jq -er '.spec.versions[] |select(.served and .storage)|.name')
  versions=$(jq -c --arg k "${crd%%.*}" --arg v "$v" '.[$k]=$v' <<<"$versions")
done
echo "Resource versions $versions"
if [[ -n ${GATEWAY_CA:-} ]]; then [[ -s $GATEWAY_CA && -r $GATEWAY_CA ]] || fail 'Expected readable PEM file in GATEWAY_CA.'; fi
# Copy only the vendor-provided configuration payload. Preserve references locally,
# so the standalone service never needs access to the platform namespace.
builtin(){
  cluster -n "$sources" get cm "trustyai-service-operator-nemo-guardrails-default-$1" -o json |
    jq -ce --arg name "lab-default-$1" --arg ns "$ns" '
    select((.data|type)=="object" and (.data|length)>0) |
    {apiVersion:"v1",kind:"ConfigMap",metadata:{name:$name,namespace:$ns},data:.data}
    + (if .binaryData then {binaryData:.binaryData} else {} end)'
}
pii=$(builtin pii) || fail 'Cannot read built-in PII configuration.'
inj=$(builtin injection) || fail 'Cannot read built-in injection configuration.'
echo "Both built-in configurations found in $sources."
# Model-free override: the built-in injection config loads the wolf-defender
# classifier. Keep NeMoGuardrails model-free by serving the local YARA flow.
inj=$(jq -ce --arg name "lab-default-injection" --arg ns "$ns" '{apiVersion:"v1",kind:"ConfigMap",metadata:{name:$name,namespace:$ns},data:.data}' "$root/assets/lab-default-injection.json") || fail 'Cannot read the local model-free injection configuration.'
echo "Using the local model-free injection configuration (no classifier model)."
if exists "$ns"; then
  project=$(cluster get namespace "$ns" -o json)
  jq -e '.metadata.labels["app.kubernetes.io/managed-by"]=="guardrail-lab"' <<<"$project" >/dev/null ||
    fail "The project $ns already exists and is not managed by this kit."
  new=false
else new=true; fi
if [[ $mode == check ]]; then
  echo 'Read-only checks complete. Only the standalone Route needs an OAuth proxy.'
  exit
fi
with_console=false
if [[ $mode == deploy-console ]]; then
  with_console=true
  # Keep a pre-existing managed OAuth Route. A fresh plugin install needs no Route.
  route_uid=''
  if ! $new;then route_uid=$(owner "$ns" route.route.openshift.io "$app");fi
  if [[ -n $route_uid || ${WITH_ROUTE:-0} == 1 ]];then mode=deploy;fi
elif ! $new;then
  dist_uid=$(owner "$ns" configmap "$app-plugin-dist")
  if [[ -n $dist_uid ]];then
    fail 'An existing plugin bundle was detected. Upgrade with scripts/plugin.sh install or remove it first via scripts/plugin.sh remove.'
  fi
fi
if $with_console || [[ $mode == deploy ]];then
  tester=${LAB_USER:-$operator}
  [[ -n $tester && $tester != system:anonymous && $tester != system:serviceaccount:* && $tester != *$'\n'* ]] ||
    fail 'Set LAB_USER to the intended interactive OpenShift login.'
  echo "Named tester $tester (this replaces the managed tester binding on upgrade)."
fi
if [[ $mode == deploy ]]; then
  command -v openssl >/dev/null || fail 'Install openssl to initialize the OAuth session Secret.'
  proxy=${OAUTH_PROXY_IMAGE:-}
  if [[ -z $proxy ]]; then
    release=$(cluster get clusterversion version -o jsonpath='{.status.desired.image}') ||
      fail 'Set OAUTH_PROXY_IMAGE to your approved OpenShift oauth-proxy image if you cannot read the release.'
    [[ -n $release ]] || fail 'Cannot resolve cluster release. Set OAUTH_PROXY_IMAGE.'
    proxy=$(cluster adm release info "$release" --image-for=oauth-proxy) ||
      fail 'Could not read the release payload. Set OAUTH_PROXY_IMAGE to the matching approved oauth-proxy pullspec.'
    [[ $proxy =~ @sha256:[a-f0-9]{64}$ ]] || fail 'Release did not resolve an oauth-proxy digest. Set OAUTH_PROXY_IMAGE.'
  fi
  [[ $proxy =~ ^[a-zA-Z0-9][a-zA-Z0-9._:/@-]+$ && $proxy == */* ]] || fail 'Invalid OAUTH_PROXY_IMAGE.'
  echo "OAuth proxy $proxy"
fi
if $new; then
  jq -n --arg ns "$ns" '{apiVersion:"v1",kind:"Namespace",metadata:{name:$ns,labels:{"app.kubernetes.io/managed-by":"guardrail-lab","opendatahub.io/dashboard":"true","opendatahub.io/generated-namespace":"true"}}}' |
    cluster create -f -
fi
# Do not mount an unrelated Secret or trust an unmanaged gateway CA on a re-run.
owner "$ns" secret "$app-keys" >/dev/null
owner "$ns" configmap "$app-gateway-ca" >/dev/null
apply_obj(){
  local obj p kind name uid
  obj=$(jq -ce --arg ns "$ns" '.metadata.namespace //= $ns | .metadata.labels["app.kubernetes.io/managed-by"]="guardrail-lab"' <<<"$1")
  p=$(jq -r '.metadata.namespace' <<<"$obj")
  name=$(jq -r '.metadata.name' <<<"$obj")
  kind=$(jq -r '(.kind|ascii_downcase)+(if (.apiVersion|contains("/")) then "."+(.apiVersion|split("/")[0]) else "" end)' <<<"$obj")
  uid=$(owner "$p" "$kind" "$name")
  if [[ -z $uid ]]; then
    cluster -n "$p" create --save-config -f - <<<"$obj"
  else
    cluster -n "$p" apply -f - <<<"$obj"
  fi
}
decode(){ lab create --dry-run=client -o json -f "$root/assets/$1.yaml" | jq -c 'if .kind=="List" then .items[] else . end'; }
if $with_console;then
  LAB_CONTEXT="$context" bash "$root/scripts/build-plugin.sh"
  console_uid=$(owner "$ns" service "$app-console")
  lab get secret "$app-console-tls" -o json --ignore-not-found | jq -r --arg uid "$console_uid" '
    if .type=="kubernetes.io/tls" and $uid!="" and
      ((.metadata.annotations["service.beta.openshift.io/originating-service-name"]=="guardrail-lab-console"
        and .metadata.annotations["service.beta.openshift.io/originating-service-uid"]==$uid)
       or any(.metadata.ownerReferences[]?; .kind=="Service" and .name=="guardrail-lab-console" and .uid==$uid))
    then empty else error("Unexpected console serving certificate or Service UID") end' >/dev/null
  decode console-service | while IFS= read -r obj; do apply_obj "$obj"; done
  binding=$(jq -cn --arg ns "$ns" --arg user "$tester" '
    {apiVersion:"rbac.authorization.k8s.io/v1",kind:"RoleBinding",metadata:{name:"guardrail-lab-console-tester",namespace:$ns},
     subjects:[{kind:"User",apiGroup:"rbac.authorization.k8s.io",name:$user}],
     roleRef:{kind:"Role",apiGroup:"rbac.authorization.k8s.io",name:"guardrail-lab-console-tester"}}')
  apply_obj "$binding"
fi
decode base | while IFS= read -r obj; do
  if [[ $mode == deploy ]]; then
    obj=$(jq -ce 'if .kind=="ServiceAccount" then
        .metadata.annotations["serviceaccounts.openshift.io/oauth-redirectreference.lab"]=
          ({kind:"OAuthRedirectReference",apiVersion:"v1",reference:{kind:"Route",name:"guardrail-lab"}}|tojson)
      else . end' <<<"$obj")
  fi
  apply_obj "$obj"
done
if [[ $mode == deploy ]]; then
  # Trust only serving certificates issued by OpenShift for this Service.
  web_uid=$(owner "$ns" service "$app-web")
  lab get secret "$app-tls" -o json --ignore-not-found | jq -r --arg uid "$web_uid" '
    if .type=="kubernetes.io/tls" and $uid!="" and
      ((.metadata.annotations["service.beta.openshift.io/originating-service-name"]=="guardrail-lab-web"
        and .metadata.annotations["service.beta.openshift.io/originating-service-uid"]==$uid)
       or any(.metadata.ownerReferences[]?; .kind=="Service" and .name=="guardrail-lab-web" and .uid==$uid))
    then empty else error("Unexpected pre-existing guardrail-lab-tls Secret or Service UID") end' >/dev/null
  session_uid=$(owner "$ns" secret "$app-session")
  if [[ -z $session_uid ]]; then
    # Create once. No cookie signing material in arguments, annotations or console output.
    openssl rand -hex 16 | tr -d '\n' |
      jq -Rs --arg ns "$ns" 'select(length==32) | {apiVersion:"v1",kind:"Secret",type:"Opaque",
        metadata:{name:"guardrail-lab-session",namespace:$ns,labels:{"app.kubernetes.io/managed-by":"guardrail-lab"}},
        data:{secret:(.|@base64)}}' | lab create -f - >/dev/null
  else
    lab get secret "$app-session" -o json | jq -e --arg uid "$session_uid" '
      .metadata.uid==$uid and .type=="Opaque" and
      ((.data.secret//"")|@base64d|test("^[0-9a-f]{32}$"))' >/dev/null ||
      fail 'Invalid managed session Secret. Verify ownership before rotating it.'
  fi
  decode route | while IFS= read -r obj; do apply_obj "$obj"; done
  binding=$(jq -cn --arg ns "$ns" --arg user "$tester" '
    {apiVersion:"rbac.authorization.k8s.io/v1",kind:"RoleBinding",metadata:{name:"guardrail-lab-tester",namespace:$ns},
     subjects:[{kind:"User",apiGroup:"rbac.authorization.k8s.io",name:$user}],
     roleRef:{kind:"Role",apiGroup:"rbac.authorization.k8s.io",name:"guardrail-lab-tester"}}')
  apply_obj "$binding"
  route=$(route_host) || fail "No HTTPS hostname assigned to the managed Route."
elif [[ $mode == deploy-local ]];then
  remove_route
fi
roles | while IFS= read -r obj; do
  p=$(jq -r '.metadata.namespace' <<<"$obj")
  if exists "$p"; then apply_obj "$obj"; else echo "Skipping absent $p."; fi
done
apply_obj "$pii"
apply_obj "$inj"
api=$(jq -er '.nemoguardrails | strings | select(test("^v[0-9]+([a-z]+[0-9]+)?$"))' <<<"$versions")
apply_obj "$(sed "1s|v1alpha1|$api|" "$root/assets/nemo.yaml" | lab create --dry-run=client -o json -f -)"
if [[ -n ${GATEWAY_CA:-} ]]; then
  apply_obj "$(lab create configmap "$app-gateway-ca" --from-file="ca.crt=$GATEWAY_CA" --dry-run=client -o json)"
fi
apply_obj "$(lab create configmap "$app-code" --from-file="$root/assets/app/" --dry-run=client -o json)"
rv=$(lab get cm "$app-code" -o jsonpath='{.metadata.resourceVersion}')
ui=$(decode ui | jq -ce --arg a "$a" --arg b "$b" --arg host "$host" --arg vs "$versions" --arg rv "$rv" --arg image "$image" '
  .spec.template.metadata.annotations["lab.openshift.ai/code-version"]=$rv |
  .spec.template.spec.containers[0].image=$image |
  .spec.template.spec.containers[0].env |= map(.value=({PLAN_A:$a,PLAN_B:$b,MAAS_HOST:$host,API_VERSIONS:$vs}[.name]))')
if [[ $mode == deploy ]]; then
  ui=$(jq -ce --arg route "$route" --arg proxy "$proxy" -f "$root/assets/oauth.jq" <<<"$ui")
fi
if $with_console;then
  dist_rv=$(lab get configmap "$app-plugin-dist" -o jsonpath='{.metadata.resourceVersion}')
  ui=$(jq -ce --arg rv "$dist_rv" -f "$root/assets/console-mount.jq" <<<"$ui")
fi
apply_obj "$ui"
lab rollout status "deployment/$app" --timeout=5m
if [[ $mode == deploy ]]; then
  if ! lab get route.route.openshift.io "$app" -o json | jq -e '
    any(.status.ingress[]?.conditions[]?; .type=="Admitted" and .status=="True")' >/dev/null; then
    echo "Router admission pending. Inspect oc get route -n $ns $app -o yaml" >&2
  fi
  echo "Sign in to OpenShift and click an example to run it."
  show_url
elif $with_console;then
  echo "Console backend deployed with an internal TLS Service. No standalone Route was created."
else
  echo "Local access only. Run bash scripts/lab.sh open in a local terminal."
fi
printf 'MaaS gateway compares A (%s) and B (%s). Choose Enter API keys in the live lab to use dashboard keys. Shared mounted keys are optional.\n' "$a" "$b"
echo "Direct NeMo is optional. Only diagnostic checks need lab-nemo to be Ready."
lab get "$nemo" lab-nemo
