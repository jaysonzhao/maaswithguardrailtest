#!/usr/bin/env bash
# Admin dashboard preview. No keys, inference, provider or guardrail updates.
set +x
set -euo pipefail
umask 077
if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
  echo 'Use Bash 4.4 or newer. On macOS use Homebrew Bash or an OpenShift web terminal.' >&2
  exit 2
fi
cd "$(dirname "$0")/.."
action=${1:-plan}
case "$action" in
  plan|apply|status|cleanup) ;;
  *) echo 'Usage: bash scripts/preview.sh [plan|apply|status|cleanup]' >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || exit 2
# Never inherit an old lab's tenant, gateway or model project for these rows.
export TENANT=models-as-a-service
MGMT_NS=${MGMT_NS:-ai-tenants}
ns=${PREVIEW_MODEL_NS:-llm}
ref=${PREVIEW_MODEL_REF:-gpt-oss-20b}
stop() { echo "STOP  $*" >&2; exit 1; }
for x in "$ns" "$ref" "$MGMT_NS"; do
  [[ $x =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ && ${#x} -le 63 ]] || stop "Invalid name"
done
echo "Dashboard preview  $(oc whoami --show-server)  $TENANT  $ns/$ref" >&2
rc=0
bash scripts/preflight.sh >&2 || rc=$?
case "$rc" in
  0) ;;
  3) echo 'Known external model conflict. Preview contains no AIGuardrail or guardrail bindings.' >&2 ;;
  *) stop "Incomplete inventory. Verify API access before continuing." ;;
esac
ait=$(oc get aitenants.maas.opendatahub.io "$TENANT" -n "$MGMT_NS" -o json)
uid=$(jq -er --arg t "$TENANT" 'select(.status.tenantNamespace==$t) | .metadata.uid | strings |
  select(test("^[a-z0-9-]{8,36}$"))' <<<"$ait") || stop 'Verify the default AITenant and UID'
if [[ $action != cleanup ]]; then
  jq -e '(.spec.oidc//null)==null' <<<"$ait" >/dev/null || stop "Review external identity group mappings first"
  mr=$(oc get maasmodelrefs.maas.opendatahub.io "$ref" -n "$ns" -o json)
  jq -e --arg t "$TENANT" '
    .metadata.deletionTimestamp==null and .spec.modelRef.kind=="LLMInferenceService" and
    (.spec.tenantRef//$t)==$t and .status.resolvedTenantRef==$t and (.status.phase|IN("Ready","Pending"))' \
    <<<"$mr" >/dev/null || stop "Expected an existing local LLMInferenceService model reference resolved to the default tenant"
  if [[ $(jq -r '.status.phase' <<<"$mr") != Ready ]]; then
    echo "WARNING  $ns/$ref is Pending. The two rows may report a pending or failed state. This preview proves no inference." >&2
  fi
fi
objects=$(jq -cn --arg ns "$ns" --arg ref "$ref" --arg uid "$uid" -f assets/preview.jq)
# Exact names and tenant-specific ownership, with no broad subject or guardrail.
g=groups.user.openshift.io
s=maassubscriptions.maas.opendatahub.io
a=maasauthpolicies.maas.opendatahub.io
kinds=("$g" "$g" "$a" "$s" "$s")
select_object() {
  desired=$(jq -c ".[$1]" <<<"$objects")
  name=$(jq -r '.metadata.name' <<<"$desired")
  kind=${kinds[$1]}
  scope=()
  if [[ $kind != "$g" ]]; then scope=(-n "$TENANT"); fi
}
inspect() {
  select_object "$1"
  live=$(oc get "$kind" "$name" "${scope[@]}" --ignore-not-found -o json)
  [[ -n "$live" ]] || return 0
  jq -e --argjson d "$desired" '
    def grants: [(.spec.subjects.groups//.spec.owner.groups//[])[]|.name]|sort;
    def noextra:
      ((.spec.subjects.users//[])==[] and (.spec.owner.users//[])==[] and
       (.spec.guardrails//[])==[] and all(.spec.modelRefs[]?;(.guardrails//[])==[]));
    (.metadata.labels as $labels | all($d.metadata.labels|to_entries[]; $labels[.key]==.value)) and
    .metadata.name==$d.metadata.name and .metadata.namespace==$d.metadata.namespace and
    .metadata.deletionTimestamp==null and .kind==$d.kind and
    (if .kind=="Group" then (.users//[])==[]
     else noextra and (grants==($d|grants)) and
       ([.spec.modelRefs[]|{name,namespace}]==[$d.spec.modelRefs[]|{name,namespace}]) and
       (if .kind=="MaaSSubscription" then .spec.priority==$d.spec.priority and
          .spec.modelRefs[0].tokenRateLimits==$d.spec.modelRefs[0].tokenRateLimits
        else true end) end)' <<<"$live" >/dev/null ||
    stop "Foreign or changed object, nonempty group, or unexpected grant: $kind/$name. Review manually."
}
for i in 0 1 2 3 4; do
  inspect "$i"
  if [[ -n $live ]]; then
    printf 'Verified  %s/%s  %s\n' "$kind" "$name" "$(jq -r '.status.phase//"present"' <<<"$live")" >&2
  elif [[ $action == status ]]; then
    stop "Missing $kind/$name"
  elif [[ $action == apply || $action == plan ]]; then
    printf 'Proposed  %s/%s\n' "$kind" "$name" >&2
    oc create --dry-run=server --validate=strict -f - <<<"$desired" >/dev/null
  fi
done
case "$action" in
  plan)
    jq '{apiVersion:"v1",kind:"List",items:.}' <<<"$objects"
    echo 'Server dry-run only. Do not apply the printed list directly.' >&2 ;;
  apply)
    for i in 0 1 2 3 4; do
      if ((i>=2)); then
        for j in 0 1; do inspect "$j"; [[ -n "$live" ]] || stop 'Preview group disappeared'; done
      fi
      inspect "$i"
      if [[ -z $live ]]; then oc create --validate=strict -f - <<<"$desired"; fi
    done
    echo 'Created or verified previews only. Leave the two groups empty. Run bash scripts/preview.sh status.' ;;
  status)
    echo 'Check Settings → MaaS governance → Subscriptions. Clear filters and search for preview-oss-. No guardrails or inference are tested here.' ;;
  cleanup)
    # Never delete entries, groups or grants edited since the initial ownership check.
    for i in 4 3 2 1 0; do
      inspect "$i"
      if [[ -n $live ]]; then oc delete "$kind" "$name" "${scope[@]}" --timeout=3m; fi
    done
    echo 'Removed preview resources only.' ;;
esac
