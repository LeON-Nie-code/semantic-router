#!/usr/bin/env bash
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
mkdir -p "${WORK:?set WORK to the benchmark work directory}"
cd "$WORK"
WORK=$PWD

router_revision=6f8721590535524e0b4a4b90a70f448fd6c7828c
tester_revision=94f6046dfd9c0c8bc0cdb24a5aa6579bac8669bf
model_revision=c1899de289a04d12100db370d81485cdf75e47ca

checkout() {
  local dir=$1 url=$2 revision=$3
  if [[ ! -d "$dir/.git" ]]; then git init -q "$dir"; fi
  git -C "$dir" fetch --depth 1 "$url" "$revision"
  git -C "$dir" checkout --detach FETCH_HEAD
}

checkout router-src https://github.com/vllm-project/semantic-router.git "$router_revision"
(
  cd router-src/src/semantic-router
  CGO_ENABLED=1 go build -trimpath -buildvcs=false -ldflags="-s -w" \
    -o "$WORK/router-6f872159" ./cmd
)
checkout kv-cache-tester https://github.com/callanjfox/kv-cache-tester.git "$tester_revision"

python3 -m venv .venv
.venv/bin/python -m pip install 'vllm==0.26.0' 'ninja==1.13.2'
python3 -m venv .bench
.bench/bin/python -m pip install \
  openai==3.65.0 transformers==5.26.0 pandas==3.1.2 numpy==2.5.5 requests==2.34.2 \
  plotly==7.2.0 huggingface_hub==2.6.0 aiohttp==3.14.5 pyyaml==6.0.4
.bench/bin/python "$root/bench/agent_kv_tier/prepare_traces.py" --out traces
.bench/bin/hf download Qwen/Qwen3-0.6B --revision "$model_revision" \
  --include '*.json' --include '*.safetensors' --include 'merges.txt'
