#!/usr/bin/env bash
set -euo pipefail
export WORK=${WORK:?set WORK to the benchmark work directory}
here=$(cd "$(dirname "$0")" && pwd)
out=${1:?result directory required}
mkdir -p "$out"

run() {
  local round=$1 policy=$2 load=$3
  local cell="$out/$round-$policy-$load"
  if [[ -f "$cell/complete" ]]; then return; fi
  printf '%s %s %s %s\n' "$(date -Is)" "$round" "$policy" "$load"
  "$here/run_arm.sh" "$policy" "$load" "$cell" "${DURATION:-600}"
}

run r1 least_request uniform
run r1 load_aware uniform
run r1 load_aware uneven
run r1 least_request uneven
run r2 least_request uneven
run r2 load_aware uneven
run r2 load_aware uniform
run r2 least_request uniform
