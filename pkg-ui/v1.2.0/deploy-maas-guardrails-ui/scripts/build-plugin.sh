#!/usr/bin/env bash
# Build and publish the console assets. Called by lab.sh after namespace setup.
set +x +v
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
ns=maas-guardrails-ui
target=guardrail-lab-plugin-dist
context=${LAB_CONTEXT:?Pass the checked OpenShift context from lab.sh}
lab(){ oc --context "$context" -n "$ns" "$@"; }
fail(){ printf 'Plugin build failed: %s\n' "$*" >&2; exit 1; }

# Use create for absent objects, or replace the exact version checked below.
# Neither path writes kubectl's last-applied annotation with the entire bundle.
version=$(lab get configmap "$target" --ignore-not-found -o json | jq -ser '
  if length==0 then ""
  elif length==1 and .[0].metadata.labels["app.kubernetes.io/managed-by"]=="guardrail-lab"
  then .[0].metadata.resourceVersion | strings | select(length>0)
  else error("Unmanaged plugin ConfigMap") end') || fail "Cannot safely update $target."

tmp=$(mktemp -d "${TMPDIR:-/tmp}/guardrail-build.XXXXXXXXXXXX")
build=guardrail-build-$(printf '%s' "${tmp##*.}" | tr '[:upper:]' '[:lower:]')
pod_created=false
source_created=false
cleanup(){
  local result=$?
  trap - EXIT
  if $pod_created; then
    if [[ $result -ne 0 ]]; then
      lab get pod "$build" -o wide >&2 || true
      lab logs "$build" -c builder --tail=40 >&2 || true
    fi
    lab delete pod "$build" --ignore-not-found --wait=false >&2 || result=1
  fi
  if $source_created; then
    lab delete configmap "$build" --ignore-not-found --wait=false >&2 || result=1
  fi
  rm -rf "$tmp"
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
mkdir "$tmp/source"
shopt -s dotglob
for f in "$root"/assets/plugin/* "$root"/assets/app/{index.html,ui.js,style.css,shield.svg}; do
  [[ -f $f && ! -L $f && ! -e "$tmp/source/${f##*/}" ]] || fail "Invalid or duplicate build input $f."
  cp "$f" "$tmp/source/"
done

# Read text only. The same bounds and key checks run again on the host, before
# any cluster output can be passed to oc. No paths or commands come from dist.
collect='
const fs = require("node:fs");
const dist = Object.create(null);
let total = 0;
for (const file of fs.readdirSync("dist", {withFileTypes:true})) {
  const key = file.name;
  if (!file.isFile() || !/^(plugin-manifest\.json|[A-Za-z0-9_-][A-Za-z0-9_.-]*\.js(?:\.LICENSE\.txt)?)$/.test(key))
    throw Error("Unexpected dist file");
  const path = "dist/"+key;
  total += fs.statSync(path).size;
  if (total > 900000 || Object.keys(dist).length >= 128) throw Error("Plugin too large");
  dist[key] = new TextDecoder("utf-8",{fatal:true}).decode(fs.readFileSync(path));
}
process.stdout.write(JSON.stringify(dist));'
case ${PLUGIN_BUILD:-bundled} in
  bundled)
    # Avoid npm and registry traffic for the default install. Let oc encode only
    # the flat directory, then apply the same bundle checks used after a build.
    lab create configmap "$target" --from-file="$root/assets/plugin-dist/" --dry-run=client -o json |
      jq -ce '.data | select(type=="object")' > "$tmp/files.json"
    ;;
  cluster)
    lab create configmap "$build" --from-file="$tmp/source/" --dry-run=client -o json |
      jq '.metadata.labels["app.kubernetes.io/managed-by"]="guardrail-lab" | .immutable=true' |
      lab create -f - >&2
    source_created=true
    sed "s/BUILD_NAME/$build/g" "$root/assets/builder.yaml" | lab create -f - >&2
    pod_created=true
    deadline=$((SECONDS+600))
    while true; do
      state=$(lab get pod "$build" -o json | jq -er '
        if .status.phase=="Failed" or .status.phase=="Succeeded" then "stopped"
        elif any(.status.conditions[]?; .type=="Ready" and .status=="True") then "ready"
        else "waiting" end')
      [[ $state != ready ]] || break
      [[ $state != stopped ]] || fail "Builder exited before collection."
      [[ $SECONDS -lt $deadline ]] || fail "Builder timed out after 10 minutes."
      sleep 3
    done
    lab exec "$build" -c builder -- node -e "$collect" | head -c 1048577 > "$tmp/files.json"
    ;;
  local)
    (
      cd "$tmp/source"
      NODE_ENV=development npm ci --legacy-peer-deps --ignore-scripts --no-audit --no-fund >&2
      NODE_ENV=production npm run build >&2
      node -e "$collect" | head -c 1048577
    ) > "$tmp/files.json"
    ;;
  *) fail 'Use bundled, cluster or local for PLUGIN_BUILD.' ;;
esac
[[ $(wc -c < "$tmp/files.json") -le 1048576 ]] || fail 'Oversized build output.'
jq -sce --arg ns "$ns" --arg name "$target" --arg rv "$version" '
  select(length==1) | .[0] |
  select(type=="object" and length<=128) |
  select(all(to_entries[];
    (.key | length<=253 and test("\\A(plugin-manifest\\.json|[A-Za-z0-9_-][A-Za-z0-9_.-]*\\.js(\\.LICENSE\\.txt)?)\\z")) and
    (.value | type=="string" and length>0))) |
  select(([.[]|utf8bytelength]|add)<=900000 and has("plugin-entry.js")) |
  (.["plugin-manifest.json"] | fromjson) as $manifest |
  select(($manifest.name // $manifest.metadata.name)=="guardrail-lab") |
  {apiVersion:"v1",kind:"ConfigMap",data:.,metadata:{
    name:$name,namespace:$ns,labels:{"app.kubernetes.io/managed-by":"guardrail-lab"}
  }} | if $rv!="" then .metadata.resourceVersion=$rv else . end
' "$tmp/files.json" > "$tmp/config.json" || fail 'Invalid plugin bundle or manifest.'
if [[ -n $version ]]; then
  lab replace -f "$tmp/config.json"
else
  lab create -f "$tmp/config.json"
fi
