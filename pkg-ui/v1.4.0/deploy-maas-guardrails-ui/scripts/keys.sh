#!/usr/bin/env bash
# Mount existing subscription-bound API keys. Never mint keys or print Secret values.
set +x +v
set -euo pipefail
umask 077
ulimit -c 0
ns=maas-guardrails-ui
app=guardrail-lab
secret=guardrail-lab-keys
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
usage() { printf 'Usage: bash scripts/keys.sh set|clear\n'; }
[[ $# -eq 1 ]] || { usage >&2; exit 2; }
case "$1" in
  set|clear) ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac
for tool in oc jq; do command -v "$tool" >/dev/null || fail "Missing $tool"; done
context=$(oc config current-context) || fail 'Select the OpenShift context first.'
[[ -n $context ]] || fail 'No OpenShift context selected.'
cluster() { oc --context "$context" -n "$ns" "$@"; }
printf 'Context %s   Project %s\n' "$context" "$ns"

# Capture only the plan names and the resource version. Leave all key material
# in pipes or unexported shell variables, including during credential rotation.
deploy=$(cluster get deployment "$app" -o json |
  jq -er --arg app "$app" '
    select(.metadata.labels["app.kubernetes.io/managed-by"]==$app)
    | [.spec.template.spec.containers[].env[]?]
    | def plan($name): [.[] | select(.name==$name) | .value]
        | select(length==1) | .[0] | strings | select(test("^[a-z0-9][a-z0-9.-]*$"));
      if length==0 then empty else [plan("PLAN_A"), plan("PLAN_B")] end
    | select(length==2 and .[0]!=.[1]) | join(" ")') ||
  fail 'Check the managed Deployment and its two distinct PLAN_A and PLAN_B values.'
read -r plan_a plan_b <<<"$deploy"
if [[ $1 == set && ( $plan_a != gpt-oss-20b-free || $plan_b != gpt-oss-20b-premium ) ]]; then
  fail 'Upgrade Guardrail Lab to the default Free and Premium assignments before setting keys.'
fi
rv=$(cluster get secret "$secret" --ignore-not-found -o json |
  jq -r --arg app "$app" '
    if .metadata.labels["app.kubernetes.io/managed-by"]==$app and .type=="Opaque"
    then (.metadata.resourceVersion // "unowned") else "unowned" end') ||
  fail 'Could not check the existing Secret.'
[[ $rv != unowned ]] || fail 'Refusing to modify an unmanaged or incompatible Secret.'

if [[ $1 == clear ]]; then
  if [[ -n $rv ]]; then
    cluster delete secret "$secret" || fail 'Secret deletion failed.'
  fi
  printf 'Local mounts cleared. Revoke the keys separately in MaaS if needed.\n'
else
  printf 'Enter two distinct MaaS API keys, one for each displayed subscription. Both are required.\n'
  unset lab_key_a lab_key_b
  IFS= read -r -s -p "A  $plan_a  " lab_key_a </dev/tty || fail 'Use an interactive terminal.'
  printf '\n' >&2
  IFS= read -r -s -p "B  $plan_b  " lab_key_b </dev/tty || fail 'Use an interactive terminal.'
  printf '\n' >&2
  [[ -n $lab_key_a && -n $lab_key_b ]] || fail 'Both keys are required. Existing credentials are unchanged. Use clear to remove the pair.'
  [[ $lab_key_a != "$lab_key_b" ]] || fail 'Use separate keys for the two subscriptions.'
  [[ $lab_key_a =~ ^sk-oai-[[:graph:]]+$ ]] || fail 'Invalid A key.'
  [[ $lab_key_b =~ ^sk-oai-[[:graph:]]+$ ]] || fail 'Invalid B key.'

  # Store the pair and both plan names in one Secret update.
  # resourceVersion makes a concurrent update fail. Avoid apply annotations
  # because client-side apply can retain a second copy of the key material.
  verb=create
  if [[ -n $rv ]]; then verb=replace; fi
  if ! printf '%s\n%s\n' "$lab_key_a" "$lab_key_b" |
    jq -Rn --arg a "$plan_a" --arg b "$plan_b" --arg rv "$rv" \
      --arg name "$secret" --arg ns "$ns" --arg app "$app" '
        input as $ka | input as $kb |
        {apiVersion:"v1",kind:"Secret",type:"Opaque",
         metadata:({name:$name,namespace:$ns,labels:{"app.kubernetes.io/managed-by":$app}}
            + if $rv=="" then {} else {resourceVersion:$rv} end),
         data:{a:($ka|@base64),"plan-a":($a|@base64),
               b:($kb|@base64),"plan-b":($b|@base64)}}' 2>/dev/null |
    cluster "$verb" -f - >/dev/null 2>&1; then
    fail "Secret $verb failed. Check access, concurrent changes and admission policies."
  fi
  unset lab_key_a lab_key_b
  printf 'Secret updated. Verify key ownership in MaaS before interpreting results.\n'
fi
cluster rollout restart "deployment/$app"
cluster rollout status "deployment/$app" --timeout=180s
