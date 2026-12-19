#!/usr/bin/env bash
# Install just one dynamic plugin, retaining the operator's other plugin names.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
name=guardrail-lab
ns=maas-guardrails-ui
plugin=consoleplugins.console.openshift.io
console=consoles.operator.openshift.io
mode=${1:-help}
case "$mode" in
  install|prepare|enable|disable|status|remove) ;;
  help|-h|--help) echo 'Usage: bash scripts/plugin.sh install|prepare|enable|disable|status|remove'; exit;;
  *) echo 'Unknown plugin command.' >&2; exit 2;;
esac
die(){ echo "Error: $*" >&2; exit 1; }
command -v jq >/dev/null && command -v oc >/dev/null || die "Install oc and jq."
context=$(oc config current-context)
[[ -n $context && $context == "${LAB_CONTEXT:-$context}" ]] || die "OpenShift context changed."
cluster(){ oc --context "$context" "$@"; }
lab(){ cluster -n "$ns" "$@"; }
manifest="$root/assets/console-plugin.yaml"
echo "OpenShift context $context"
# An empty successful read means the plugin has not been created. A denied read is fatal.
owner(){
  cluster get "$plugin" "$name" --ignore-not-found -o json | jq -ser '
    if length==0 then ""
    elif length==1 and .[0].metadata.labels["app.kubernetes.io/managed-by"]=="guardrail-lab"
      and .[0].spec.backend.service.namespace=="maas-guardrails-ui"
      and .[0].spec.backend.service.name=="guardrail-lab-console"
    then .[0].metadata.uid | strings | select(length>0)
    else error("Unmanaged ConsolePlugin or unexpected backend") end'
}
# Guard against concurrent console changes with a resourceVersion test. Only one
# named member is touched. The command can be rerun after a conflicting update.
set_enabled(){
  local action=$1 matrix patch
  matrix=$(cluster get "$console" cluster -o json)
  patch=$(jq -ce --arg action "$action" --arg name "$name" -f "$root/assets/console-list.jq" <<<"$matrix")
  if [[ $patch != '[]' ]]; then
    cluster patch "$console" cluster --type=json -p "$patch"
  fi
  cluster get "$console" cluster -o json | jq -e --arg name "$name" --arg action "$action" '
     (((.spec.plugins//[])|index($name))!=null)==($action=="enable")' >/dev/null ||
     die "Console operator plugin list changed. Check status."
}
status(){
  cluster get "$plugin" "$name" --ignore-not-found
  cluster get "$console" cluster -o json |
    jq -r --arg n "$name" 'if ((.spec.plugins//[])|index($n))!=null then "Enabled in the console operator" else "Disabled in the console operator" end'
  lab get deployment "$name" --ignore-not-found
  local link
  # Print only the public build metadata. Verify that the console serves this
  # same version after the pod rollout and console reconciliation.
  if ! lab get configmap "$name-plugin-dist" --ignore-not-found -o json |
    jq -r '.data["plugin-manifest.json"] | fromjson |
      "Plugin bundle in ConfigMap: \(.name) \(.version) (build \(.buildHash))"'; then
    echo 'Could not read plugin bundle metadata.' >&2
  fi
  if link=$(cluster get consoles.config.openshift.io cluster -o jsonpath='{.status.consoleURL}') && [[ $link == https://* ]]; then
    printf 'Open %s/guardrail-lab\n' "${link%/}"
  else echo 'Open Home → Guardrail Lab in the OpenShift web console.'; fi
}
if [[ $mode == status ]];then status;exit;fi
uid=$(owner) || die "Cannot establish ConsolePlugin ownership."
if [[ -z $uid ]];then
  cluster get "$console" cluster -o json | jq -e --arg name "$name" '((.spec.plugins//[])|index($name))==null' >/dev/null ||
    die "The name already occurs in the console operator without a managed ConsolePlugin. Inspect the existing registration."
fi
case "$mode" in
  disable|remove)
    if [[ -n $uid ]]; then
      set_enabled disable
      if [[ $mode == remove ]];then
        [[ $(owner) == "$uid" ]] || die 'Registration changed.'
        cluster delete "$plugin" "$name" --timeout=90s
      fi
    fi
    if [[ $mode == remove ]];then
      LAB_CONTEXT="$context" bash "$root/scripts/lab.sh" remove-console
    fi
    echo 'Refresh open console tabs after reconciliation.'
    exit;;
  prepare|install)
    minor=$(cluster get clusterversion version -o jsonpath='{.status.desired.version}')
    [[ $minor =~ ^4\.([0-9]+)\. && ${BASH_REMATCH[1]} -ge 22 ]] || die 'This package targets OpenShift 4.22 or later in the 4.x stream. Check console SDK compatibility before use.'
    echo "Target $minor. The plugin uses the 4.22 console API."
    cluster apply --dry-run=server -f "$manifest" >/dev/null
    LAB_CONTEXT="$context" bash "$root/scripts/lab.sh" deploy-console
    [[ $(owner) == "$uid" ]] || die 'ConsolePlugin changed during preparation.'
    if [[ -z $uid ]]; then cluster create --save-config -f "$manifest";else cluster apply -f "$manifest";fi
    if [[ $mode == prepare ]];then
      echo 'Plugin resources prepared. The operator plugin list is unchanged.'
      exit
    fi;;
  enable) [[ -n $uid ]] || die 'Run prepare or install first.';;
esac
lab rollout status deployment/"$name" --timeout=5m
lab get service "$name-console" -o name
lab get configmap "$name-plugin-dist" -o name
[[ -n $(owner) ]] || die 'No registration.'
set_enabled enable
status
echo 'Wait for the console to reconcile, refresh your tab and choose Home → Guardrail Lab.'
