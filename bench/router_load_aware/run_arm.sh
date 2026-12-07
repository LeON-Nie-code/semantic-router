#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=${WORK:?set WORK to the benchmark work directory}
cd "$work"
policy=${1:?policy}
load=${2:?load}
out=${3:?output directory}
duration=${4:-600}
base=${BASE_PORT:-18750}
router_port=$((base+3))
metrics_port=$((base+4))
case "$policy" in load_aware|least_request) ;; *) exit 2 ;; esac
case "$load" in uniform|uneven) ;; *) exit 2 ;; esac
export PATH="$PWD/.venv/bin:$PATH"
export HF_HUB_OFFLINE=1
rev=c1899de289a04d12100db370d81485cdf75e47ca
model=Qwen/Qwen3-0.6B
mkdir -p "$(dirname "$out")"
mkdir "$out"
sed -e "s/@POLICY@/$policy/g" -e "s/@BACKEND_A@/$((base+1))/g" \
  -e "s/@BACKEND_B@/$((base+2))/g" -e "s/@ROUTER_PORT@/$router_port/g" \
  "$here/config.yaml.in" >"$out/router.yaml"
pids=()
cleanup() {
  for pid in "${pids[@]}"; do
    kill -- "-$pid" 2>/dev/null || true
  done
  wait || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
ready() {
  for _ in $(seq 1 120); do
    kill -0 "$1" || return 1
    if curl -fsS --max-time 2 "$2" >/dev/null 2>&1; then return 0; fi
    sleep 5
  done
  echo "Timed out waiting for $2" >&2
  return 1
}
rope='{"rope_parameters":{"rope_type":"yarn","factor":4.0,"original_max_position_embeddings":32768,"rope_theta":1000000},"max_position_embeddings":131072}'
gpus=("${GPU_A:-0}" "${GPU_B:-1}")
[[ "${gpus[0]}" != "${gpus[1]}" ]]
for i in 0 1; do
  CUDA_VISIBLE_DEVICES=${gpus[i]} setsid .venv/bin/vllm serve "$model" --revision "$rev" --host 127.0.0.1 \
    --port "$((base+1+i))" --max-model-len 131072 --hf-overrides "$rope" --max-num-seqs 4 \
    --enable-prefix-caching --kv-cache-memory-bytes 25769803776 >"$out/replica$((i+1)).log" 2>&1 &
  pids+=("$!")
done
for i in 0 1; do ready "${pids[i]}" "http://127.0.0.1:$((base+1+i))/health"; done
OTEL_SDK_DISABLED=true setsid ./router-6f872159 -config "$out/router.yaml" -gateway standalone \
  -api-port "$((base+5))" -metrics-port "$metrics_port" -port "$((base+6))" >"$out/router.log" 2>&1 &
pids+=("$!")
ready "$!" "http://127.0.0.1:$router_port"/v1/models
if [[ "$load" == uneven ]]; then
  setsid .bench/bin/python "$here/bypass.py" "http://127.0.0.1:$((base+1))" 8 3000 1024 "$model" >"$out/bypass.log" 2>&1 &
  pids+=("$!")
  sleep 20
  kill -0 "$!"
fi
(while :; do
  t=$(date +%s)
  for i in 1 2; do
    curl -fsS --max-time 2 "http://127.0.0.1:$((base+i))/metrics" |
      awk -v t="$t" -v r="$i" '/^vllm:num_requests_(waiting|running)\{/ {split($1,a,"{"); print t, "replica"r, a[1], $2}'
  done
  curl -fsS --max-time 2 "http://127.0.0.1:$metrics_port"/metrics |
    awk -v t="$t" '/^llm_upstream_load_aware_picks_total/ {print t, "router", $1, $2}'
  sleep 5
done) >"$out/samples.txt" &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true; cleanup' EXIT
tokenizer=$(.bench/bin/python - "$model" "$rev" <<'PYTHON'
import sys

from huggingface_hub import snapshot_download

model, revision = sys.argv[1:]
print(
    snapshot_download(
        model,
        revision=revision,
        local_files_only=True,
        allow_patterns=["*.json", "merges.txt"],
    )
)
PYTHON
)
.bench/bin/python kv-cache-tester/trace_replay_tester.py --api-endpoint "http://127.0.0.1:$router_port" \
  --trace-directory traces --tokenizer "$tokenizer" --start-users 4 --max-users 16 --max-ttft 60 \
  --test-duration "$duration" --max-context 32000 --warm-prefix-pct 0.5 --timing-strategy think-only \
  --recycle --seed 0 --trace-seed 0 --prompt-seed 0 --skip-graphs --no-color --output-dir "$out" >"$out/client.log" 2>&1
for i in 1 2; do curl -fsS --max-time 5 "http://127.0.0.1:$((base+i))/metrics" >"$out/replica$i.metrics"; done
curl -fsS --max-time 5 "http://127.0.0.1:$metrics_port"/metrics >"$out/router.metrics"
test -s "$out/detailed_results.csv"
if [[ "$load" == uneven ]]; then
  kill -0 "${pids[3]}"
fi
touch "$out/complete"
