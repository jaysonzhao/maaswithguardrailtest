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
bash scripts/maas.sh render     Print local YAML templates with demo defaults
bash scripts/maas.sh preflight  Read external model inventory, stop on conflict
bash scripts/maas.sh check      Read the current MaaS, prerequisites and node status
bash scripts/maas.sh enable     Enable missing DSC components and default MaaS gateway
bash scripts/maas.sh deploy     Provision or verify tenant, model, NeMo and access
bash scripts/maas.sh status     Verify demo resources and inspect gateway policies
bash scripts/maas.sh cleanup    Remove demo workloads and access, keep infrastructure
Read SKILL.md before a write. Check the current oc context and the selected tenant.
HELP
}
[[ $# -eq 1 ]] || { usage; exit 2; }
ACTION=$1
case "$ACTION" in
  help|-h|--help) usage; exit 0 ;;
  preflight) exec bash "$DIR/scripts/preflight.sh" ;;
  render|check|enable|deploy|status|cleanup) ;;
  *) usage; exit 2 ;;
esac
LLM_VERSION=${LLM_VERSION:-v1alpha1}
[[ "$LLM_VERSION" == v1alpha1 || "$LLM_VERSION" == v1alpha2 ]] || fail "Unsupported LLMInferenceService version"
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
    -e "s|__MATCH_KEY__|${MATCH_KEY:-}|g" -e "s|__MODEL_URI__|$MODEL_URI|g" \
    -e "s|__LLM_VERSION__|$LLM_VERSION|g" -e "s|__PHASES__|$PHASES|g" "$ASSETS/$1.yaml"
}
if [[ "$ACTION" == render ]]; then
  TENANT_NS=ai-tenant-$TENANT; GW=$TENANT; HOST=$TENANT-maas.apps.example.test
  MATCH_KEY=maas.opendatahub.io/gateway-access-$TENANT
  if [[ "$TENANT" == models-as-a-service ]]; then
    TENANT_NS=$TENANT; GW=maas-default-gateway; HOST=maas.apps.example.test
    MATCH_KEY=maas.opendatahub.io/gateway-access
  fi
  GW_SVC=$GW-openshift-default; HTTPS_PORT=https
  echo '# Preview only. The tenant binding, discovery and readiness gates run in deploy.'
  printf '# Desired AITenant spec.guardrails entry  %s\n' "$(cat "$ASSETS/tenant-pii.json")"
  for file in gateway route tenant model model-ref sa-oss-pii-only sa-oss-protected nemo guardrail authorization sub-oss-pii-only sub-oss-protected; do
    if [[ "$TENANT" == models-as-a-service && "$file" == tenant ]]; then continue; fi
    if [[ $REUSE_MODEL == 1 && ( $file == model || $file == model-ref ) ]]; then continue; fi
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
  local TENANT=models-as-a-service TENANT_NS GW GW_NS="$GW_NS" HOST MAAS_URL MAAS_HOST=${BASE_HOST:-}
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
  local versions
  versions=$(oc get crd "$LLM" -o json | jq -r '.spec.versions[]|select(.served)|.name')
  if ! grep -qx "$LLM_VERSION" <<<"$versions"; then
    grep -qx v1alpha2 <<<"$versions" || fail "No compatible LLMInferenceService API"
    LLM_VERSION=v1alpha2
  fi
  note "LLMInferenceService API $LLM_VERSION"
  oc explain aitenant.spec.guardrails >/dev/null
  oc explain maassubscription.spec.modelRefs.guardrails >/dev/null
  oc explain nemoguardrails.spec.aiGatewayMode >/dev/null
  oc explain aiguardrail.spec.checks >/dev/null
  for check in pii injection; do
    oc get cm "trustyai-service-operator-nemo-guardrails-default-$check" -n "$APPS_NS" -o name
  done
  if [[ $REUSE_MODEL == 1 ]]; then return 0; fi
  jq -e 'any(.items[]; (.spec.unschedulable!=true)
    and ((.status.allocatable["nvidia.com/gpu"]//"0")|tonumber)>0
    and .metadata.labels["gpulab.example.com/pool"]!="showroom"
    and any(.status.conditions[]?;.type=="Ready" and .status=="True")
    and any(.status.conditions[]?;.type=="DiskPressure" and .status=="False"))' <<<"$nodes_json" >/dev/null ||
    fail "No schedulable NVIDIA GPU node without disk pressure. Showroom fake GPUs cannot run this model."
}
setup_tenant() {
  local obj domain curr_ns
  obj=$(read_obj "$AIT" "$TENANT" "$MGMT_NS")
  if [[ "$TENANT" == models-as-a-service ]]; then
    MATCH_KEY=maas.opendatahub.io/gateway-access
  else
    MATCH_KEY=maas.opendatahub.io/gateway-access-$TENANT
  fi
  if [[ "$TENANT" != models-as-a-service && -n "$obj" ]] && ! owned <<<"$obj"; then
    [[ ${USE_EXISTING_TENANT:-} == "$TENANT" ]] || fail "Existing tenant. Review the tenant-wide impact, then set USE_EXISTING_TENANT=$TENANT if dedicated to this demo."
  elif [[ -z "$obj" ]]; then
    [[ "$TENANT" != models-as-a-service ]] || fail "The operator must create the default tenant"
    curr_ns=$(oc get ns "ai-tenant-$TENANT" --ignore-not-found -o name)
    [[ -z "$curr_ns" ]] || fail "Reserved namespace exists without AITenant. Use a fresh name."
    GW=$TENANT
    domain=$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
    HOST=${MAAS_HOST:-$TENANT-maas.$domain}
    check_owner "$GATE" "$GW" "$GW_NS"
    allow_routes "$INFRA"
    create_gateway
    apply_one tenant "$AIT" "$TENANT" "$MGMT_NS"
  fi
  wait_json "$AIT" "$TENANT" "$MGMT_NS" "$active" 600
  discover_tenant
  wait_json "$MTC" default-tenant "$TENANT_NS" "$ready" 600
  gateway_ok
  health "$MAAS_URL" 12
  note "Target $MGMT_NS/$TENANT -> $TENANT_NS, $GW_NS/$GW, $MAAS_URL"
}
guard_scope() {
  local at mtc refs
  check_external
  at=$(oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json)
  mtc=$(oc get "$MTC" default-tenant -n "$TENANT_NS" -o json)
  jq -e '(.spec.oidc//null)==null' <<<"$at" >/dev/null || fail "Demo uses OpenShift TokenReview. Use a tenant without external OIDC."
  jq -e --argjson b "$(cat "$ASSETS/tenant-pii.json")" '(.spec.guardrails//[])|length==0 or .==[$b]' <<<"$at" >/dev/null ||
    fail "Pre-existing AITenant checks would alter the comparison. Use an isolated tenant."
  jq -e '(.spec.guardrails//[])|length==0' <<<"$mtc" >/dev/null ||
    fail "Pre-existing MaasTenantConfig checks would alter the comparison."
  if [[ "$PII_MODE" == both ]] && jq -e '.spec.apiTranslation.enabled==true' <<<"$mtc" >/dev/null; then
    fail "API translation may exclude output checks. Select an isolated tenant or explicitly choose PII_MODE=input."
  fi
  refs=$(oc get "$MR" -A -o json)
  if [[ $REUSE_MODEL == 0 ]]; then
    jq -e --arg t "$TENANT" --arg n "$MODEL_NS" --arg r "$REF" '
      all(.items[]; .metadata.name!=$r or .metadata.namespace==$n or (.status.resolvedTenantRef//.spec.tenantRef//"models-as-a-service")!=$t)' <<<"$refs" >/dev/null ||
      fail "Another $REF is already published or pending here. Inspect its namespace and use REUSE_MODEL=1 with MODEL_NS when Ready."
  else
    verify_reuse
  fi
  if [[ $REUSE_MODEL == 1 ]] || ! jq -e --arg t "$TENANT" --arg ns "$MODEL_NS" --arg ref "$REF" '
    all(.items[]; (.status.resolvedTenantRef//.spec.tenantRef//"models-as-a-service")!=$t or
    (.metadata.name==$ref and .metadata.namespace==$ns))' <<<"$refs" >/dev/null; then
    [[ ${ACCEPT_TENANT_PII:-} == "$TENANT" ]] ||
      fail "PII will cover existing models in $TENANT. Review first. To accept this impact set ACCEPT_TENANT_PII=$TENANT."
  fi
}
check_external() {
  TENANT="$TENANT" MGMT_NS="$MGMT_NS" bash "$DIR/scripts/preflight.sh"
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
  dns_label "$backend"
  oc get "$LLM" "$backend" -n "$MODEL_NS" -o json | jq -e "$ready" >/dev/null ||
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
    owned <<<"$ns_json" || fail "Choose a new dedicated service account namespace. Existing namespace is outside this demo."
  fi
  if [[ $REUSE_MODEL == 0 ]]; then allow_routes "$SA_NS"; fi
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
  local limit=$((SECONDS+180)) gwpol modelpol
  while :; do
    gwpol=$(oc get authpolicies.kuadrant.io -n "$GW_NS" -o json)
    modelpol=$(oc get tokenratelimitpolicies.kuadrant.io -n "$MODEL_NS" -o json)
    if jq -e --arg gw "$GW" 'any(.items[]; .spec.targetRef.name==$gw and any(.status.conditions[]?;.type=="Enforced" and .status=="True"))' <<<"$gwpol" >/dev/null &&
       jq -e '(.items|length)>0 and all(.items[];any(.status.conditions[]?;.type=="Enforced" and .status=="True"))' <<<"$modelpol" >/dev/null; then
      note "Gateway authorization and project token rate policies report Enforced=True"; return 0
    fi
    if ((SECONDS>=limit)); then policy_table; fail "Missing gateway AuthPolicy or unenforced token policy. Check RHCL and targetRef."; fi
    sleep 5
  done
}
demo_status() {
  local x
  discover_tenant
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
  if [[ $REUSE_MODEL == 0 ]]; then check_owner "$MR" "$REF" "$MODEL_NS"; check_owner "$LLM" "$REF" "$MODEL_NS"; fi
  check_owner "$AUTH" oss-demo-access "$TENANT_NS"
  check_owner "$RAIL" oss-checks "$TENANT_NS"; check_owner "$NEMO" oss-nemo "$TENANT_NS"
  project
  if [[ $REUSE_MODEL == 0 ]]; then
    apply_one model "$LLM" "$REF" "$MODEL_NS"
    oc wait --for=condition=Ready "$LLM/$REF" -n "$MODEL_NS" --timeout=35m
    apply_one model-ref "$MR" "$REF" "$MODEL_NS"
  fi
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
  if [[ $REUSE_MODEL == 0 ]]; then check_owner "$MR" "$REF" "$MODEL_NS"; check_owner "$LLM" "$REF" "$MODEL_NS"; fi
  check_owner "$NEMO" oss-nemo "$TENANT_NS"
  oc get "$AIT" "$TENANT" -n "$MGMT_NS" -o json |
    jq -e --argjson b "$(cat "$ASSETS/tenant-pii.json")" --arg p "$current" '
      [.spec.guardrails[]?|select(.ref.name=="oss-checks")] as $bindings |
      ($bindings==[] or ($bindings==[$b] and $p!=""))' >/dev/null ||
    fail "Tenant binding has changed or the corresponding demo policy is missing"
  # A tenant-wide attachment may have acquired additional consumers since deployment.
  oc get "$MR" -A -o json | jq -e --arg t "$TENANT" --arg m "$REF" --arg ns "$MODEL_NS" --arg ack "${ACCEPT_TENANT_PII:-}" '
    $ack==$t or
    all(.items[]; (.status.resolvedTenantRef//.spec.tenantRef//"models-as-a-service")!=$t or
    (.metadata.name==$m and .metadata.namespace==$ns))' >/dev/null || fail "Other models will lose tenant PII. Review dependencies and set ACCEPT_TENANT_PII=$TENANT explicitly before cleanup."
  oc get "$SUB" -n "$TENANT_NS" -o json |jq -e '
    all(.items[]|select(.metadata.name!="oss-pii-only" and .metadata.name!="oss-protected");
      all((.spec.guardrails[]?,.spec.modelRefs[]?.guardrails[]?);.ref.name!="oss-checks"))' >/dev/null || fail "Other subscriptions use the policy"
  oc get "$MTC" default-tenant -n "$TENANT_NS" -o json|jq -e 'all(.spec.guardrails[]?;.ref.name!="oss-checks")' >/dev/null || fail "Tenant config uses the policy"
  for x in oss-pii-only oss-protected; do remove_owned "$SUB" "$x" "$TENANT_NS"; done
  remove_owned "$AUTH" oss-demo-access "$TENANT_NS"
  if [[ $REUSE_MODEL == 0 ]]; then
    remove_owned "$MR" "$REF" "$MODEL_NS"
    remove_owned "$LLM" "$REF" "$MODEL_NS"
  fi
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
    version
    if [[ "$TENANT" == models-as-a-service ]]; then check_external; fi
    if [[ $REUSE_MODEL == 0 && $SA_NS != "$MODEL_NS" ]]; then fail "Use SA_NS=MODEL_NS for new deployments"; fi
    nodes; prereqs; check_base; deploy_demo ;;
  status) version; check_external; demo_status ;;
  cleanup) cleanup_demo ;;
esac
