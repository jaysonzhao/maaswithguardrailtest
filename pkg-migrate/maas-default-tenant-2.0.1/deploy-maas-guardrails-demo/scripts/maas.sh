#!/usr/bin/env bash
# Single entry point for a pre-existing OpenShift AI 3.6 default tenant.
set +x +v
set -euo pipefail
umask 077
dir=$(cd "$(dirname "$0")" && pwd)
mode=${1:-help}
if [[ $# -gt 0 ]]; then shift; fi
die(){ echo "$*" >&2; exit 2; }
usage(){
  cat <<'HELP'
MaaS default tenant migration 2.0.1  |  Guardrail Lab 1.4.0
  rhcl   [--disk] [--repeat-after 60]       Check operator, WASM, Envoy and node status (read-only)
  check  [--gateway-host HOST] [--ca PEM]    Diagnose dashboard/API health (read-only)
  status                                       Show retirement scope (read-only)
  plan   [--plan NEWFILE]                      Create maas-plan.json (no cluster writes)
  apply  --gateway-host HOST [--plan FILE] [--ca PEM]
         Retire the two external stacks and rails-lab, configure the existing
         Free and Premium plans, install or upgrade the console plugin.
         Retiring a subscription or tenant can permanently revoke its API keys.
  verify --gateway-host HOST [--ca PEM]        Verify live default tenant and gateway
  ui     --gateway-host HOST [--ca PEM]        Recheck migration and install the plugin
  test   --gateway-host HOST [--ca PEM]        Prompt for two hidden keys and send tests
Review plan and confirm the trusted gateway DNS name before apply. See references/migration-guide.md.
HELP
}
case "$mode" in
  help|-h|--help) usage; exit 0 ;;
  rhcl) exec python3 -B "$dir/maas-rhcl-check.py" "$@" ;;
  check) exec python3 -B "$dir/maas-doctor.py" check --logs "$@" ;;
  status|plan|verify) exec python3 -B "$dir/migrate.py" "$mode" "$@" ;;
  test) exec python3 -B "$dir/compare.py" "$@" ;;
  apply|ui) ;;
  *) usage >&2; exit 2 ;;
esac
args=("$@")
host=''
pem=''
while [[ $# -gt 0 ]]; do
  case "$1" in
    --gateway-host) host=${2:?missing hostname}; shift 2 ;;
    --gateway-host=*) host=${1#*=}; shift ;;
    --ca) pem=${2:?missing PEM file}; shift 2 ;;
    --ca=*) pem=${1#*=}; shift ;;
    --plan) [[ $# -gt 1 && $mode == apply ]] || die 'Use --plan FILE with apply.'; shift 2 ;;
    --plan=*) [[ $mode == apply ]] || die 'Use --plan FILE with apply.'; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die 'Use --gateway-host HOST and optionally --ca PEM or --plan FILE.' ;;
  esac
done
[[ -n "$host" ]] || die 'Use --gateway-host with the trusted exact DNS name displayed by plan.'
for tool in python3 jq oc; do command -v "$tool" >/dev/null || die "Install $tool first."; done
ui=${UI_DIR:-"$dir/../../deploy-maas-guardrails-ui"}
if [[ ! -f "$ui/scripts/plugin.sh" && -z ${UI_DIR:-} ]]; then
  for skill in "$dir"/../../skill-*/SKILL.md; do
    if [[ -f "$skill" ]] && grep -qx 'name: deploy-maas-guardrails-ui' "$skill"; then ui=$(dirname "$skill"); break; fi
  done
fi
[[ -f "$ui/scripts/plugin.sh" && -f "$ui/scripts/lab.sh" ]] || die 'Extract both bundled directories or set UI_DIR to the trusted UI package.'
jq -e '.name=="guardrail-lab" and .version=="1.4.0"' "$ui/assets/plugin-dist/plugin-manifest.json" >/dev/null ||
  die 'Use the bundled Guardrail Lab 1.4.0 plugin.'
unset PLAN_A PLAN_B
export DEFAULT_HOST="$host"
export GATEWAY_CA="$pem"
ctx=$(oc config current-context)
[[ -n "$ctx" ]] || die 'Log in with oc and select the intended context.'
server=$(oc --context "$ctx" whoami --show-server)
export LAB_CONTEXT="$ctx"
same_cluster(){
  [[ "$(oc config current-context)" == "$ctx" && "$(oc --context "$ctx" whoami --show-server)" == "$server" ]] ||
    die 'OpenShift server or context changed. Check the current state before continuing.'
}
bash "$ui/scripts/lab.sh" check
# Retain an existing named console tester unless the operator specifies LAB_USER.
if [[ -z ${LAB_USER:-} ]]; then
  project=$(oc --context "$ctx" get namespace maas-guardrails-ui -o name --ignore-not-found)
  if [[ -n $project ]]; then
    current=$(oc --context "$ctx" -n maas-guardrails-ui get rolebinding.rbac.authorization.k8s.io guardrail-lab-console-tester --ignore-not-found -o json)
    if [[ -n $current ]]; then
      LAB_USER=$(jq -er 'select(.metadata.labels["app.kubernetes.io/managed-by"]=="guardrail-lab" and (.subjects|length)==1 and .subjects[0].kind=="User") | .subjects[0].name|strings|select(length>0)' <<<"$current") ||
        die 'Check existing console tester RBAC before changing it.'
    fi
  fi
fi
if [[ -z ${LAB_USER:-} ]]; then LAB_USER=$(oc --context "$ctx" whoami); fi
[[ $LAB_USER != system:* && $LAB_USER != *$'\n'* ]] || die 'Set LAB_USER to the intended interactive login.'
export LAB_USER
printf 'Console tester %s\n' "$LAB_USER"
same_cluster
if [[ $mode == apply ]]; then
  python3 -B "$dir/migrate.py" apply "${args[@]}"
else
  python3 -B "$dir/migrate.py" verify "${args[@]}"
fi
same_cluster
echo 'MaaS verified. If the plugin upgrade fails here, correct its prerequisites and rerun ui with the same host.'
bash "$ui/scripts/plugin.sh" install
same_cluster
bash "$ui/scripts/plugin.sh" status
echo 'Reload the OpenShift console. Open Home → Guardrail Lab. Use two dashboard-issued keys to test through the MaaS gateway.'
