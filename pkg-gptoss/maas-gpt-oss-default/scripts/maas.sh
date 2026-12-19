#!/usr/bin/env bash
set -Eeuo pipefail
set +x
umask 077
if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
  echo 'Use Bash 4.4 or newer. On macOS use Homebrew Bash or an OpenShift web terminal.' >&2
  exit 2
fi
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
usage() {
  cat <<'HELP'
bash scripts/maas.sh render     Print the seven native guardrail objects for review
bash scripts/maas.sh preflight  Read external model inventory, stop on conflict
bash scripts/maas.sh check      Read the current MaaS, prerequisites and node status
bash scripts/maas.sh enable     Enable missing DSC components and default MaaS gateway
bash scripts/maas.sh switch     Stop oss-rails-lab GPT-OSS, then wait for llm GPT-OSS
bash scripts/maas.sh deploy     Attach native checks only after a safe model switch
bash scripts/maas.sh status     Verify demo resources and inspect gateway policies
bash scripts/maas.sh cleanup    Remove demo workloads and access, keep infrastructure
Read SKILL.md before a write. Check the current oc context and the selected tenant.
HELP
}
[[ $# -eq 1 ]] || { usage; exit 2; }
ACTION=$1
case "$ACTION" in
  help|-h|--help) usage; exit 0 ;;
  preflight) exec "$BASH" "$DIR/scripts/preflight.sh" ;;
  plan|switch|stop|verify|smoke) exec "$BASH" "$DIR/scripts/switch.sh" "$ACTION" ;;
  render|check|enable|deploy|status|cleanup) ;;
  *) usage; exit 2 ;;
esac
CERT=${CERT_NAME:-router-certs-default}
dns_label "$CERT"
# This renderer uses validated scalars and fixed arrays. Never evaluate manifest text.
render() {
  sed -e "s|__TENANT__|$TENANT|g" -e "s|__TENANT_NS__|${TENANT_NS:-}|g" \
    -e "s|__MGMT_NS__|$MGMT_NS|g" -e "s|__MODEL_NS__|$MODEL_NS|g" \
    -e "s|__SA_NS__|$SA_NS|g" -e "s|__MODEL_REF__|$REF|g" \
    -e "s|__GW__|${GW:-}|g" -e "s|__GW_NS__|$GW_NS|g" \
    -e "s|__HOST__|${HOST:-}|g" -e "s|__CERT__|$CERT|g" \
    -e "s|__GW_SVC__|${GW_SVC:-}|g" -e "s|__HTTPS_PORT__|${HTTPS_PORT:-}|g" \
    -e "s|__MATCH_KEY__|${MATCH_KEY:-}|g" \
    -e "s|__PHASES__|$PHASES|g" "$ASSETS/$1.yaml"
}
if [[ "$ACTION" == render ]]; then
  TENANT_NS=models-as-a-service
  echo '# Review only. The existing llm/gpt-oss-20b backend, model reference and Gateway are preserved.'
  printf '# Desired AITenant spec.guardrails entry  %s\n' "$(cat "$ASSETS/tenant-pii.json")"
  for file in sa-oss-pii-only sa-oss-protected nemo guardrail authorization sub-oss-pii-only sub-oss-protected; do
    echo '---'; render "$file"
  done
  exit
fi
for tool in oc jq curl sed; do command -v "$tool" >/dev/null || fail "Missing $tool"; done
tls=()
if [[ -n ${CA_BUNDLE:-} ]]; then [[ -r "$CA_BUNDLE" ]] || fail "Unreadable CA_BUNDLE"; tls=(--cacert "$CA_BUNDLE"); fi
note "Context $(oc config current-context)  Server $(oc whoami --show-server)  Account $(oc whoami)"
note "DSC $DSC  Tenant $TENANT  Model project $MODEL_NS  PII $PII_MODE"
# Only NotFound becomes empty. Failures such as Forbidden always stop a write.
read_obj() { oc get "$1" "$2" -n "$3" --ignore-not-found -o json; }
owned() {
  jq -e --arg name "$OWNER" --arg t "$TENANT" '
    .metadata.labels["app.kubernetes.io/managed-by"]==$name and
    .metadata.labels["demo.openshift.ai/tenant"]==$t' >/dev/null
}
check_owner() {
  local obj
  obj=$(read_obj "$1" "$2" "$3")
  [[ -z "$obj" ]] || owned <<<"$obj" || fail "Refusing to modify existing $1/$2 in $3"
}
apply_one() {
  local yaml
  check_owner "$2" "$3" "$4"
  yaml=$(render "$1")
  oc apply --server-side --field-manager="$OWNER" --validate=strict --dry-run=server -f - <<<"$yaml" >/dev/null
  oc apply --server-side --field-manager="$OWNER" --validate=strict -f - <<<"$yaml"
}
wait_json() {
  local type=$1 name=$2 ns=$3 test=$4 limit=$5 start=$SECONDS obj
  note "Waiting for $ns/$type/$name (up to ${limit}s)"
  while :; do
    obj=$(read_obj "$type" "$name" "$ns")
    if [[ -n "$obj" ]] && jq -e "$test" <<<"$obj" >/dev/null; then return; fi
    if (( SECONDS-start >= limit )); then
      jq -c '.status|{phase,conditions}' <<<"$obj" >&2
      fail "Timed out waiting for $ns/$type/$name. Check events and references."
    fi
    sleep 5
  done
}
ready='any(.status.conditions[]?; .type=="Ready" and .status=="True")'
active='(.status.phase=="Active" or any(.status.conditions[]?;.type=="Ready" and .status=="True")) and ((.status.tenantNamespace//"")|length>0)'
health() {
  local endpoint=$1 tries=${2:-1} i
  for ((i=1;i<=tries;i++)); do
    if curl -q -fsS --connect-timeout 5 --max-time 12 "${tls[@]}" "$endpoint/maas-api/health" | jq -e '.status=="healthy"' >/dev/null; then
      note "Healthy $endpoint/maas-api/health"; return 0
    fi
    if ((i<tries)); then sleep 5; fi
  done
  fail "MaaS health failed at $endpoint. Inspect DNS, TLS, gateway, Route and DB."
}
version() {
  dsc_json=$(oc get datasciencecluster "$DSC" -o json)
  jq -r '.status.release.version, (.status.conditions[]?|select(.type|IN("Ready","AIGatewayReady","ModelsAsAServiceReady","KserveReady","TrustyAIReady"))|[.type,.status,.reason]|join(" "))' <<<"$dsc_json"
  jq -e '(.status.release.version//"")|test("^3\\.6\\.")' <<<"$dsc_json" >/dev/null || fail "This kit targets OpenShift AI 3.6.x"
}
nodes() {
  nodes_json=$(oc get nodes -o json)
  jq -r '.items[]|[.metadata.name,"GPU="+(.status.allocatable["nvidia.com/gpu"]//"0"),"DiskPressure="+([.status.conditions[]|select(.type=="DiskPressure")|.status][0]//"?"),"GPU product="+(.metadata.labels["nvidia.com/gpu.product"]//"-")]|join("  ")' <<<"$nodes_json"
  if jq -e 'any(.items[].status.conditions[]; .type=="DiskPressure" and .status=="True")' <<<"$nodes_json" >/dev/null; then
    note "WARNING  A worker reports DiskPressure. Check nodefs and imagefs headroom before pulling large images."
  fi
}
prereqs() {
  oc get namespace openshift-user-workload-monitoring >/dev/null
  oc get csv -n openshift-operators -l '!olm.copiedFrom' -o json | jq -e '
    any(.items[]; (.metadata.name|startswith("rhcl-operator.")) and .status.phase=="Succeeded"
    and ((.spec.version|split("-")[0]|split(".")|map(tonumber)) >= [1,5,1]))' >/dev/null ||
    fail "Check RHCL 1.5.1 or later in openshift-operators. See references/platform.md"
  oc get kuadrant -A -o json | jq -e '.items|length==1 and .[0].metadata.namespace=="kuadrant-system" and any(.[0].status.conditions[]?;.type=="Ready" and .status=="True")' >/dev/null ||
    fail "Expected one ready Kuadrant instance in kuadrant-system"
  oc get authorino authorino -n kuadrant-system -o json | jq -e '.spec.listener.tls.enabled==true' >/dev/null ||
    fail "Configure Authorino TLS first. See references/platform.md"
  oc get gatewayclass.gateway.networking.k8s.io openshift-default -o json |jq -e 'any(.status.conditions[]?;.type=="Accepted" and .status=="True")' >/dev/null || fail "OpenShift GatewayClass is not accepted"
}
gateway_ok() {
  oc get "$GATE" "$GW" -n "$GW_NS" -o json | jq -e '
    .metadata.annotations["security.opendatahub.io/authorino-tls-bootstrap"]=="true" and
    .metadata.annotations["opendatahub.io/managed"]=="false" and
    any(.status.conditions[]?;.type=="Programmed" and .status=="True")' >/dev/null ||
    fail "Inspect $GW annotations, listeners and Programmed condition"
}
check_base() {
  local TENANT=models-as-a-service TENANT_NS GW GW_NS="$GW_NS" HOST MAAS_URL MAAS_HOST=${DEFAULT_HOST:-}
  local item
  for item in ModelsAsAServiceReady AIGatewayReady TrustyAIReady KserveReady; do
    jq -e --arg c "$item" 'any(.status.conditions[]?;.type==$c and .status=="True")' <<<"$dsc_json" >/dev/null ||
      fail "DSC $item is not True. Inspect its status and see references/platform.md"
  done
  for item in "$AIT" "$MTC" "$LLM" "$MR" "$AUTH" "$SUB" "$NEMO" "$RAIL"; do oc get crd "$item" -o name; done
  discover_tenant; gateway_ok
  oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json|jq -e "$active" >/dev/null || fail "Default tenant is not active"
  base_config=$(oc get "$MTC" default-tenant -n "$TENANT_NS" -o json)
  jq -e "$ready" <<<"$base_config" >/dev/null || fail "MaasTenantConfig/default-tenant is not ready"
  INFRA=$(jq -er '.status.infraNamespace|strings|select(length>0)' <<<"$base_config")
  dns_label "$INFRA"
  oc get secret maas-db-config -n "$INFRA" -o name
  oc get deploy maas-api -n "$INFRA"
  oc rollout status deployment/maas-api -n "$INFRA" --timeout=120s
  health "$MAAS_URL" "${1:-1}"
}
create_gateway() {
  local cert_guess services route_info
  if [[ -z ${CERT_NAME:-} ]]; then
    cert_guess=$(oc get ingresscontroller default -n openshift-ingress-operator -o jsonpath='{.spec.defaultCertificate.name}')
    CERT=${cert_guess:-router-certs-default}
  fi
  dns_label "$CERT"
  [[ "$HOST" =~ ^[A-Za-z0-9][A-Za-z0-9.-]+$ ]] || fail "Invalid hostname"
  oc get secret "$CERT" -n "$GW_NS" -o name
  apply_one gateway "$GATE" "$GW" "$GW_NS"
  oc wait --for=condition=Programmed "$GATE/$GW" -n "$GW_NS" --timeout=5m
  gateway_ok
  # Reuse a matching autogenerated route only if it selects this gateway.
  services=$(oc get svc -n "$GW_NS" -o json |jq -c --arg g "$GW" '[.items[] | select(.metadata.labels["gateway.networking.k8s.io/gateway-name"]==$g or .metadata.labels["istio.io/gateway-name"]==$g or .metadata.name==($g+"-openshift-default")) |select(any(.spec.ports[]?;.port==443))]')
  [[ $(jq length <<<"$services") == 1 ]] || fail "Expected one gateway Service on port 443 for $GW"
  GW_SVC=$(jq -r '.[0].metadata.name' <<<"$services")
  HTTPS_PORT=$(jq -er '.[0].spec.ports[]|select(.port==443)|.name|strings|select(length>0)' <<<"$services")
  dns_label "$GW_SVC"; dns_label "$HTTPS_PORT"
  route_info=$(oc get routes.route.openshift.io -n "$GW_NS" -o json |jq -c --arg host "$HOST" '[.items[]|select(.spec.host==$host)]')
  if [[ $(jq length <<<"$route_info") == 0 ]]; then
    apply_one route routes.route.openshift.io "$GW-access" "$GW_NS"
  else
    jq -e --arg svc "$GW_SVC" 'length==1 and .[0].spec.to.name==$svc' <<<"$route_info" >/dev/null || fail "Hostname $HOST already routes to a different service"
  fi
}
allow_routes() {
  local ns=$1 old
  old=$(oc get ns "$ns" -o json|jq -r --arg k "$MATCH_KEY" '.metadata.labels[$k]//""')
  case "$old" in
    true) return 0 ;;
    '') oc label namespace "$ns" "$MATCH_KEY=true" ;;
    *) fail "Conflicting $MATCH_KEY in namespace $ns" ;;
  esac
}
enable_base() {
  local TENANT=models-as-a-service GW=maas-default-gateway HOST MATCH_KEY=maas.opendatahub.io/gateway-access
  local secret gwobj found_infra
  if jq -e 'any(.status.conditions[]?;.type=="ModelsAsAServiceReady" and .status=="True")' <<<"$dsc_json" >/dev/null; then
    note "MaaS already reports Ready. Preserving the current gateway, DB and tenant."
    if jq -e 'any(.spec.components.trustyai,.spec.components.kserve; .managementState!="Managed")' <<<"$dsc_json" >/dev/null; then
      oc patch dsc "$DSC" --type=merge -p '{"spec":{"components":{"kserve":{"managementState":"Managed"},"trustyai":{"managementState":"Managed"}}}}'
    fi
  else
    found_infra=$(oc get namespace "$DEFAULT_INFRA" --ignore-not-found -o name)
    [[ -n "$found_infra" ]] || oc create namespace "$DEFAULT_INFRA"
    secret=$(oc get secret maas-db-config -n "$DEFAULT_INFRA" --ignore-not-found -o name)
    if [[ -z "$secret" ]]; then
      [[ -s ${DB_URL_FILE:-} ]] || fail "Supply DB_URL_FILE for PostgreSQL 14+ or pre-create maas-db-config"
      grep -Eq '^postgres(ql)?://.+[?&]sslmode=(require|verify-ca|verify-full)(&|$)' "$DB_URL_FILE" || fail "Require a PostgreSQL TLS URI"
      [[ $(wc -l <"$DB_URL_FILE") -eq 0 ]] || fail "Use printf to store the DB URL without newline"
      oc create secret generic maas-db-config -n "$DEFAULT_INFRA" --from-file=DB_CONNECTION_URL="$DB_URL_FILE"
    fi
    gwobj=$(read_obj "$GATE" "$GW" "$GW_NS")
    if [[ -z "$gwobj" ]] || owned <<<"$gwobj"; then
      HOST=${BASE_HOST:-maas.$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')}
      allow_routes "$DEFAULT_INFRA"; allow_routes "$APPS_NS"
      create_gateway
    else
      gateway_ok
      note "Existing default Gateway preserved. Check allowedRoutes for $DEFAULT_INFRA."
    fi
    oc patch dsc "$DSC" --type=merge --patch-file="$ASSETS/enable.json" --dry-run=server >/dev/null
    oc patch dsc "$DSC" --type=merge --patch-file="$ASSETS/enable.json"
  fi
  for c in ModelsAsAServiceReady KserveReady TrustyAIReady AIGatewayReady; do
    oc wait "dsc/$DSC" --for="condition=$c" --timeout=15m
  done
  wait_json "$AIT" "$TENANT" "$MGMT_NS" "$active" 600
  version; check_base 12
}

validate_schema() {
  oc explain aitenant.spec.guardrails >/dev/null
  oc explain maassubscription.spec.modelRefs.guardrails >/dev/null
  oc explain nemoguardrails.spec.aiGatewayMode >/dev/null
  oc explain aiguardrail.spec.checks >/dev/null
  for check in pii injection; do
    oc get cm "trustyai-service-operator-nemo-guardrails-default-$check" -n "$APPS_NS" -o name
  done
}
setup_tenant() {
  discover_tenant
  wait_json "$MTC" default-tenant "$TENANT_NS" "$ready" 600
  gateway_ok
  health "$MAAS_URL" 12
  note "Using $MGMT_NS/$TENANT -> $TENANT_NS, $GW_NS/$GW, $MAAS_URL"
}
guard_scope() {
  local at mtc
  check_external
  at=$(oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json)
  mtc=$(oc get "$MTC" default-tenant -n "$TENANT_NS" -o json)
  jq -e '(.spec.oidc//null)==null' <<<"$at" >/dev/null || fail "Demo uses OpenShift TokenReview. Use a tenant without external OIDC."
  jq -e --argjson b "$(cat "$ASSETS/tenant-pii.json")" '(.spec.guardrails//[])|length==0 or .==[$b]' <<<"$at" >/dev/null ||
    fail "Pre-existing AITenant checks would alter the comparison. Review existing policy dependencies."
  jq -e '(.spec.guardrails//[])|length==0' <<<"$mtc" >/dev/null ||
    fail "Pre-existing MaasTenantConfig checks would alter the comparison."
  if [[ "$PII_MODE" == both ]] && jq -e '.spec.apiTranslation.enabled==true' <<<"$mtc" >/dev/null; then
    fail "API translation may exclude output checks. Choose PII_MODE=input."
  fi
  verify_reuse
  [[ ${ACCEPT_TENANT_PII:-} == "$TENANT" ]] ||
    fail "The PII binding covers all existing local models. Review scope and set ACCEPT_TENANT_PII=$TENANT."
}
check_external() {
  TENANT="$TENANT" MGMT_NS="$MGMT_NS" "$BASH" "$DIR/scripts/preflight.sh"
}
verify_reuse() {
  local model backend
  [[ "$MODEL_NS" != "$SA_NS" ]] || fail "Use a separate SA_NS for existing models"
  model=$(oc get "$MR" "$REF" -n "$MODEL_NS" -o json)
  backend=$(jq -er --arg t "$TENANT" '
    select(.spec.modelRef.kind=="LLMInferenceService" and .status.resolvedTenantRef==$t and
      (.spec.tenantRef//$t)==$t and .status.phase=="Ready" and
      ((.status.endpoint//"")|length)>0 and .metadata.deletionTimestamp==null)
    |.spec.modelRef.name|strings|select(length>0)' <<<"$model") ||
    fail "$MODEL_NS/$REF must be a Ready local MaaSModelRef on $TENANT. Refusing to change the backend."
  [[ $backend == "$REF" ]] || fail "Expected $MODEL_NS/$REF, found $backend"
  oc get "$LLM" "$backend" -n "$MODEL_NS" -o json | jq -e '
    .metadata.deletionTimestamp==null and .metadata.annotations["serving.kserve.io/stop"]!="true" and
    any(.status.conditions[]?;.type=="Ready" and .status=="True")'  >/dev/null ||
    fail "Reused LLMInferenceService $MODEL_NS/$backend unavailable"
  note "Reuse $MODEL_NS/$REF without changing the backend or model project. Service accounts in $SA_NS."
}
project() {
  local ns_json
  ns_json=$(oc get namespace "$SA_NS" --ignore-not-found -o json)
  if [[ -z "$ns_json" ]]; then
    oc create namespace "$SA_NS" --dry-run=client -o json |jq --arg t "$TENANT" --arg owner "$OWNER" '
      .metadata.labels={"app.kubernetes.io/managed-by":$owner,"demo.openshift.ai/tenant":$t,
        "opendatahub.io/dashboard":"true","opendatahub.io/generated-namespace":"true"}' | oc create -f -
  else
    owned <<<"$ns_json" || fail "The service account namespace is already managed elsewhere. Review ownership."
  fi
}
bind_pii() {
  local obj patch
  obj=$(oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json)
  patch=$(jq -ce --argjson b "$(cat "$ASSETS/tenant-pii.json")" '
    if (.spec.guardrails//[])==[$b] then []
    elif (.spec.guardrails//[])!=[] then error("Unexpected tenant policy")
    else [{op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion},
          {op:"add",path:"/spec/guardrails",value:[$b]}] end' <<<"$obj")
  if [[ "$patch" != '[]' ]]; then
    oc patch "$AIT" "$TENANT" -n "$MGMT_NS" --type=json -p "$patch" --dry-run=server >/dev/null
    oc patch "$AIT" "$TENANT" -n "$MGMT_NS" --type=json -p "$patch"
  fi
}
wait_filters() {
  local label start=$SECONDS pp
  sleep 10
  pp=$(oc get deployment -n "$GW_NS" -o json |jq -er --arg t "$TENANT" --arg g "$GW" '
    [.items[].metadata.name] as $names |
    (["payload-processing-"+$t,$t+"-payload-processing","payload-processing-"+$g,"payload-processing"]
    | map(select(. as $name | $names|index($name)!=null)) | first // empty)') || fail "Find payload-processing deployment in $GW_NS"
  oc rollout status "deployment/$pp" -n "$GW_NS" --timeout=10m
  label=$(oc get deploy "$pp" -n "$GW_NS" -o json|jq -er '.spec.selector.matchLabels|to_entries|map(.key+"="+.value)|join(",")|select(length>0)')
  until oc get pods -n "$GW_NS" -l "$label" -o json |jq -e '
    (.items|length)>0 and all(.items[]; .metadata.deletionTimestamp==null and any(.status.conditions[]?;.type=="Ready" and .status=="True"))' >/dev/null; do
    ((SECONDS-start < 720)) || fail "Old payload-processing replicas have not drained"
    sleep 5
  done
}
policy_table() {
  oc get authpolicies.kuadrant.io,tokenratelimitpolicies.kuadrant.io -A -o json |
    jq -r '.items[]|[.metadata.namespace,.kind,.metadata.name,.spec.targetRef.name,([.status.conditions[]?|select(.type=="Enforced")|.status][0]//"?")]|join("  ")'
}
assert_policies() {
  local limit=$((SECONDS+180)) gwpol modelpol names
  names=$(oc get "$SUB" oss-protected -n "$TENANT_NS" -o json | jq -ce --arg model "$REF" --arg ns "$MODEL_NS" '
    [.status.tokenRateLimitStatuses[]?|select(.namespace==$ns and .model==$model)|.name|strings]|
    if length>0 then unique else ["maas-trlp-"+$model] end')
  while :; do
    gwpol=$(oc get authpolicies.kuadrant.io -n "$GW_NS" -o json)
    modelpol=$(oc get tokenratelimitpolicies.kuadrant.io -n "$MODEL_NS" -o json)
    if jq -e --arg gw "$GW" 'any(.items[]; .spec.targetRef.name==$gw and any(.status.conditions[]?;.type=="Enforced" and .status=="True"))' <<<"$gwpol" >/dev/null &&
       jq -e --argjson names "$names" '.items as $pol | all($names[]; . as $n |
         any($pol[]; .metadata.name==$n and any(.status.conditions[]?;.type=="Enforced" and .status=="True")))' <<<"$modelpol" >/dev/null; then
      note "Gateway authorization and GPT-OSS token rate policies report Enforced=True"; return 0
    fi
    if ((SECONDS>=limit)); then policy_table; fail "Missing gateway AuthPolicy or unenforced token policy. Check RHCL and targetRef."; fi
    sleep 5
  done
}
demo_status() {
  local x
  discover_tenant
  verify_reuse
  health "$MAAS_URL"
  oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json |jq -e --argjson b "$(cat "$ASSETS/tenant-pii.json")" 'any(.spec.guardrails[]?;.==$b)' >/dev/null || fail "Missing tenant PII"
  oc get "$MTC" default-tenant -n "$TENANT_NS" -o json|jq -e "$ready" >/dev/null || fail "Tenant configuration not ready"
  oc get "$LLM,$MR" -n "$MODEL_NS"
  oc get "$NEMO,$RAIL,$SUB,$AUTH" -n "$TENANT_NS"
  oc get "$MR" "$REF" -n "$MODEL_NS" -o json |jq -e --arg t "$TENANT" '
    (.status.phase=="Ready" or any(.status.conditions[]?;.type=="Ready" and .status=="True"))
    and .status.resolvedTenantRef==$t and ((.status.endpoint//"")|length)>0' >/dev/null || fail "Unexpected model tenant, endpoint or phase"
  oc get "$NEMO" oss-nemo -n "$TENANT_NS" -o json |jq -e '.status.phase=="Ready" and .spec.aiGatewayMode and (.spec.exposeRoute==false)' >/dev/null || fail "NeMo provider not ready or exposed"
  oc get "$RAIL" oss-checks -n "$TENANT_NS" -o json |jq -e --argjson phases "$(if [[ $PII_MODE == both ]]; then echo '["Input","Output"]'; else echo '["Input"]'; fi)" '
    any(.status.conditions[]?;.type=="Accepted" and .status=="True") and
    any(.spec.checks[]; .name=="pii" and (.phases|sort)==($phases|sort)) and
    any(.spec.checks[]; .name=="prompt-injection" and .phases==["Input"])' >/dev/null || fail "Check the accepted policy and PII_MODE"
  for x in oss-pii-only oss-protected; do
    oc get "$SUB" "$x" -n "$TENANT_NS" -o json|jq -e --arg s "$x" --arg m "$REF" --arg ns "$MODEL_NS" --arg sa "$SA_NS" '
      .status.phase=="Active" and
      (.spec.guardrails//[])==[] and .spec.owner.users==["system:serviceaccount:"+$sa+":"+$s] and
      (.spec.owner.groups//[])==[] and (.spec.modelRefs|length)==1 and
      (.spec.modelRefs[0] | .name==$m and .namespace==$ns and
       ((.guardrails//[]) == (if $s=="oss-protected" then [{ref:{name:"oss-checks"},checks:["prompt-injection"]}] else [] end)))' >/dev/null || fail "Check subscription $x"
  done
  oc get "$AUTH" oss-demo-access -n "$TENANT_NS" -o json | jq -e --arg ns "$MODEL_NS" --arg ref "$REF" --arg sa "$SA_NS" '
    .status.phase=="Active" and (.spec.subjects.groups//[])==[] and
    ((.spec.subjects.users//[])|sort)==(["oss-pii-only","oss-protected"]|map("system:serviceaccount:"+$sa+":"+.)) and
    any(.spec.modelRefs[]?; .name==$ref and .namespace==$ns)' >/dev/null || fail "Verify the matching Active authorization policy"
  assert_policies
  note "Ready for the client tests at $MAAS_URL. Run bash scripts/demo.sh all"
}
deploy_demo() {
  local x
  validate_schema
  setup_tenant
  guard_scope
  for x in oss-pii-only oss-protected; do
    check_owner "$SUB" "$x" "$TENANT_NS"; check_owner sa "$x" "$SA_NS"
  done
  check_owner "$AUTH" oss-demo-access "$TENANT_NS"
  check_owner "$RAIL" oss-checks "$TENANT_NS"; check_owner "$NEMO" oss-nemo "$TENANT_NS"
  project
  apply_one nemo "$NEMO" oss-nemo "$TENANT_NS"
  wait_json "$NEMO" oss-nemo "$TENANT_NS" '.status.phase=="Ready"' 1200
  oc get deploy -n "$INFRA" -o json | jq -r '.items[]|select(.metadata.name|contains("oss-nemo"))|[.metadata.name,.status.readyReplicas,.spec.replicas]|map(tostring)|join(" ")'
  apply_one guardrail "$RAIL" oss-checks "$TENANT_NS"
  oc wait --for=condition=Accepted "$RAIL/oss-checks" -n "$TENANT_NS" --timeout=5m
  guard_scope
  bind_pii
  for x in oss-pii-only oss-protected; do apply_one "sa-$x" sa "$x" "$SA_NS"; done
  apply_one authorization "$AUTH" oss-demo-access "$TENANT_NS"
  check_external
  for x in oss-pii-only oss-protected; do apply_one "sub-$x" "$SUB" "$x" "$TENANT_NS"; done
  wait_json "$AUTH" oss-demo-access "$TENANT_NS" '.status.phase=="Active"' 300
  for x in oss-pii-only oss-protected; do
    wait_json "$SUB" "$x" "$TENANT_NS" '.status.phase=="Active"' 300
  done
  wait_json "$MR" "$REF" "$MODEL_NS" '(.status.phase=="Ready" or any(.status.conditions[]?;.type=="Ready" and .status=="True")) and ((.status.endpoint//"")|length)>0' 600
  wait_filters
  demo_status
}


remove_owned() {
  local current
  current=$(read_obj "$1" "$2" "$3")
  [[ -n "$current" ]] || return 0
  owned <<<"$current" || fail "Refusing to remove unrelated $1/$2"
  oc delete "$1" "$2" -n "$3" --timeout=5m --ignore-not-found
}
cleanup_demo() {
  local x at patch current
  [[ ${ACCEPT_TENANT_PII:-} == "$TENANT" ]] || fail "Set ACCEPT_TENANT_PII=$TENANT to acknowledge removal of shared PII. REMOVE_DEMO is also required."
  [[ ${REMOVE_DEMO:-} == "$TENANT" ]] || fail "Set REMOVE_DEMO=$TENANT to retire this demo"
  discover_tenant
  current=$(oc get namespace "$SA_NS" --ignore-not-found -o json)
  [[ -z "$current" ]] || owned <<<"$current" || fail "Unrelated namespace $SA_NS"
  current=$(read_obj "$RAIL" oss-checks "$TENANT_NS")
  [[ -z "$current" ]] || owned <<<"$current" || fail "Existing guardrail is not owned by this demo"
  check_external
  for x in oss-pii-only oss-protected; do
    check_owner "$SUB" "$x" "$TENANT_NS"; check_owner sa "$x" "$SA_NS"
  done
  check_owner "$AUTH" oss-demo-access "$TENANT_NS"
  check_owner "$NEMO" oss-nemo "$TENANT_NS"
  oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json |
    jq -e --argjson b "$(cat "$ASSETS/tenant-pii.json")" --arg p "$current" '
      [.spec.guardrails[]?|select(.ref.name=="oss-checks")] as $bindings |
      ($bindings==[] or ($bindings==[$b] and $p!=""))' >/dev/null ||
    fail "Tenant binding has changed or the corresponding demo policy is missing"
  # Leave shared serving resources intact. Check other guardrail consumers.
  oc get "$SUB" -n "$TENANT_NS" -o json |jq -e '
    all(.items[]|select(.metadata.name!="oss-pii-only" and .metadata.name!="oss-protected");
      all((.spec.guardrails[]?,.spec.modelRefs[]?.guardrails[]?);.ref.name!="oss-checks"))' >/dev/null || fail "Other subscriptions use the policy"
  oc get "$MTC" default-tenant -n "$TENANT_NS" -o json|jq -e 'all(.spec.guardrails[]?;.ref.name!="oss-checks")' >/dev/null || fail "Tenant config uses the policy"
  for x in oss-pii-only oss-protected; do remove_owned "$SUB" "$x" "$TENANT_NS"; done
  remove_owned "$AUTH" oss-demo-access "$TENANT_NS"
  for x in oss-pii-only oss-protected; do remove_owned sa "$x" "$SA_NS"; done
  at=$(oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json)
  patch=$(jq -ce --argjson b "$(cat "$ASSETS/tenant-pii.json")" '
    (.spec.guardrails//[]) as $all |
    if any($all[];.ref.name=="oss-checks" and .!=$b) then error("Modified policy binding")
    elif ($all|index($b))==null then []
    else [{op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion},
          {op:"remove",path:("/spec/guardrails/"+($all|index($b)|tostring))}] end' <<<"$at")
  if [[ "$patch" != '[]' ]]; then
    [[ -n "$current" ]] || fail "Cannot verify ownership of the missing policy. Review the remaining binding."
    oc patch "$AIT" "$TENANT" -n "$MGMT_NS" --type=json -p "$patch"
    wait_filters
  fi
  remove_owned "$RAIL" oss-checks "$TENANT_NS"
  remove_owned "$NEMO" oss-nemo "$TENANT_NS"
  note "Removed demo workloads. Retained namespaces, tenant, gateway, Route, DB and platform configuration."
}
case "$ACTION" in
  check) version; nodes; prereqs; check_base; policy_table
    note "Base checks passed. Review Enforced status and run the end-to-end client after publication." ;;
  enable) version; prereqs; enable_base ;;
  deploy)
    version; check_external
    "$BASH" "$DIR/scripts/switch.sh" verify
    prereqs; check_base; deploy_demo ;;
  status) version; check_external; "$BASH" "$DIR/scripts/switch.sh" verify; demo_status ;;
  cleanup) cleanup_demo ;;
esac
