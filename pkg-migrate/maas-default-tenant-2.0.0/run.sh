#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
export UI_DIR="$root/deploy-maas-guardrails-ui"
exec bash "$root/deploy-maas-guardrails-demo/scripts/maas.sh" "$@"
