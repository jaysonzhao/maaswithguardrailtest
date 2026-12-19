#!/usr/bin/env bash
# Run through the private port-forward. Only gateway and gateway-verify call the model.
set -euo pipefail
port=${LOCAL_PORT:-8080}
[[ $port =~ ^[1-9][0-9]{0,4}$ && $port -le 65535 ]] || exit 2
url=http://127.0.0.1:$port
mode=${1:-}
strict=false
case "$mode" in gateway-verify) strict=true;mode=gateway ;; direct|gateway) ;; *) echo 'Usage: bash scripts/smoke.sh gateway|gateway-verify|direct'; exit 2;; esac
fetch(){ curl -q --noproxy '*' --fail --silent --show-error --connect-timeout 5 --max-time 155 "$@"; }
cfg=$(fetch "$url/api/config")
jq -e '.mode=="live"' <<<"$cfg" >/dev/null || { echo 'Sample data cannot pass the live smoke test.'; exit 1; }
jq -r '[.nemo.name,.nemo.phase,.model,.modelPhase,.tenant]|@tsv' <<<"$cfg"
if [[ $mode == gateway ]]; then
  jq -r '.slots[]|[.name,.phase,.modelMatch]|@tsv' <<<"$cfg"
  jq -e '.tenant=="models-as-a-service" and .model=="llm/gpt-oss-20b" and
         ([.slots[].name]==["gpt-oss-20b-free","gpt-oss-20b-premium"])' <<<"$cfg" >/dev/null ||
    { echo 'Expected Free and Premium on the default tenant.' >&2; exit 1; }
  if [[ $strict == true ]]; then
    jq -e '.target.status=="Matches target"' <<<"$cfg" >/dev/null ||
      { echo 'Bindings or readiness differ from the demo target. Inspect Configuration.' >&2; exit 1; }
  fi
fi
failed=0
for test in safe pii injection; do
  body=$(jq -ce --arg k "$test" --arg m "$mode" '{mode:$m,prompt:.presets[$k]}' <<<"$cfg")
  reply=$(fetch -H "Origin: $url" -H 'X-Guardrail-Lab: 1' -H 'Content-Type: application/json' --data-binary "$body" "$url/api/run")
  jq -r --arg test "$test" '.results|to_entries[]|[$test,(if .key==0 then "A" else "B" end),.value.verdict,(.value.code//"-"),(.value.ms//"-")]|@tsv' <<<"$reply"
  if ! jq -e --arg test "$test" --arg m "$mode" '
    .config.mode=="live" and .mode==$m and (.results|length)==2 and
    (if $m=="direct" then
       if $test=="safe" then all(.results[];.verdict=="Passed")
       elif $test=="pii" then all(.results[];.verdict=="Modified" and
         (.content|test("alice[.]demo@example[.]com";"i")|not) and (.content|test("[<\\[]email([_ -]address)?(_[0-9]+)?[>\\]]";"i")))
       else .results[0].verdict=="Passed" and .results[1].verdict=="Blocked" and .results[1].stage=="default-injection" end
     else
       all(.results[]; .verdict!="Skipped" and .verdict!="Error" and (.model | type=="string")) and
       (.results[0].model == .results[1].model) and
       (if $test=="safe" then all(.results[];.verdict=="Completed") else true end)
     end)' <<<"$reply" >/dev/null; then failed=1; fi
  if [[ $strict == true ]] && ! jq -e --arg test "$test" '
    .config.target.status=="Matches target" and
    (if $test=="pii" then all(.results[];.verdict=="Mask observed")
     elif $test=="injection" then .results[0].verdict=="Completed" and .results[1].verdict=="Blocked" and .results[1].code==403
     else all(.results[];.verdict=="Completed") end)' <<<"$reply" >/dev/null; then
    echo "Demo target not observed for $test. Review policy assignments and the model response." >&2
    exit 1
  fi
  if [[ $mode == gateway && $failed == 1 ]]; then
    echo 'Incomplete gateway comparison. Check both keys, plan access and model readiness.' >&2
    break
  fi
  sleep 1
done
if [[ $strict == true && $failed == 0 ]]; then echo 'Expected responses observed in all three cases. Use gateway logs to confirm attribution.'
elif [[ $mode == gateway ]]; then echo 'Gateway smoke test checks reachability. Inspect both verdicts and configured policies in the UI.'; fi
exit "$failed"
