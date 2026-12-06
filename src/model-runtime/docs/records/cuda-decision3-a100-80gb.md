# Decision 3 service results on NVIDIA A100-SXM4-80GB

All six official Decision 3 recipes served the fixed text workload on a single
A100-SXM4-80GB with MIG disabled. The native model runtime at
`271f38dd46c6cf779ca0cce378d4a0904158f27e` completed 3,684 requests with no
HTTP or transport errors, non-finite results, OOM responses, or missing
answers, including warmup and stability requests. The results cover this
source revision and the environment below. Official CUDA image qualification
remains open. See [#5143](https://github.com/vllm-project/semantic-router/issues/5143).

## Environment and execution path

- CPU quota of 14 cores and memory limit of about 248 GiB. The runtime used 14
  threads, one recipe per process, and CUDA device 0.
- NVIDIA driver 595.91.07, Python 3.12.3, PyTorch 2.12.1+cu132, Triton 3.7.1,
  and FLA core 0.5.2.
- The runtime was installed into a virtual environment on a provider-managed
  base image with display tag `cuda13.2.1-py3.12-torch2.12.1.1`. The provider
  reported a base-image digest, recorded in the companion JSON. The registry
  reference was unavailable, so the digest could not be independently
  verified. The installed runtime environment has no verified image digest.
- FLA handled the chunk gated delta rule. Causal conv1d used
  `torch-reference`. All six engine receipts reported zero fused layers and
  recorded CUDA graph captures and replays alongside eager execution.
- The model cards reported approximate numerics and unverified goldens. The
  checks below measure stability within a recipe. Reference parity,
  multimodal inputs, sustained load, and A100 40GB are outside this run.

## Workload

Serve each pinned package through the native `/v1/systemone` HTTP endpoint
with result caching disabled (`--result-cache-entries 0`). Use the 24 fixed
text cases in the [machine-readable record](cuda-decision3-a100-80gb.json).
Each case contains Choice, Noul, and Score questions. At concurrency 1, 4,
and 16, cycle through the same panel for 96 warmup requests followed by 96
timed requests. Compare five repeats of the first case to its initial answer,
then repeat that comparison after the long-text request. Restart the process
and compare three cases to their initial answers. Categorical answers use
exact matching and numeric fields use `atol=1e-5, rtol=1e-5`.

Latency is client-observed loopback HTTP latency. Throughput counts successful
requests over timed wall-clock duration. Load-to-ready includes verification,
loading, calibration, and warmup. Filesystem and compilation caches may
already be populated. NVML device memory includes CUDA context and non-PyTorch
allocations. The device peak is sampled every 100 ms and can miss shorter
transients. The JSON also records PyTorch allocated and reserved memory.

## Results

Each performance cell lists p50 / p95 latency in ms, followed by requests per
second. Each recipe completed 614 requests with zero observed failures and
passed the repeat, post-long-input, and restart checks.

| Recipe | Concurrency 1 | Concurrency 4 | Concurrency 16 | Load to ready (s) | Ready / sampled peak device memory (GiB) |
| --- | --- | --- | --- | ---: | ---: |
| d3-edge | 13.68 / 16.61 (69.46) | 47.93 / 73.19 (87.52) | 140.82 / 169.20 (108.94) | 9.92 | 4.08 / 4.08 |
| d3-lite | 18.14 / 23.72 (52.20) | 44.90 / 87.68 (68.03) | 270.35 / 346.25 (57.86) | 10.58 | 4.60 / 4.60 |
| d3-nano | 21.56 / 29.91 (42.68) | 58.48 / 89.10 (61.19) | 223.97 / 273.30 (68.77) | 16.87 | 7.37 / 7.43 |
| d3-mini | 41.54 / 52.88 (24.28) | 127.06 / 183.01 (30.42) | 503.03 / 576.01 (31.30) | 18.33 | 12.35 / 12.95 |
| d3-flash | 54.22 / 72.97 (17.40) | 177.87 / 269.24 (20.72) | 792.70 / 930.95 (19.54) | 18.73 | 18.04 / 20.14 |
| d3 | 150.87 / 233.04 (6.06) | 577.07 / 927.74 (5.97) | 2546.81 / 2977.93 (6.11) | 57.04 | 50.74 / 54.59 |

## Evidence

The JSON pins the package revisions and per-file SHA-256 hashes and records
package sizes, kernel and graph receipts, and the complete workload definition.
Build the text panel in repetition order, cycling through the eight texts at
each repetition count. Concatenate each text without an added separator and
number cases starting at zero. Construct the long case by appending the
repeated text to its prefix and use the same questions. The input hashes refer
to the resulting panel array and long-case object, each ending in a newline
after serialization. The raw-output hashes refer to the original
`requests.jsonl` bytes for each recipe, including newlines. Raw outputs and
the capture scripts are retained in a separate evidence archive.

## Reproduce

Use an idle A100 80 GB with MIG disabled, Python 3.12, and the CUDA PyTorch
stack above. Start from a local checkout of the
[tested runtime revision](https://github.com/vllm-project/semantic-router/commit/271f38dd46c6cf779ca0cce378d4a0904158f27e)
and a Python environment with PyTorch 2.12.1+cu132 and Triton 3.7.1 available.
From the repository root:

```bash
git switch --detach 271f38dd46c6cf779ca0cce378d4a0904158f27e
python -m pip install -c src/model-runtime/requirements-lock.txt ./src/model-runtime fla-core==0.5.2
```

For each recipe, fetch the files listed under `package_files_sha256` from its
pinned Hub revision. Use `hf download <repo> <file> --revision <sha> --local-dir <dir>`
and verify the listed SHA-256 values before serving. Use one process at a time.
For example, with the verified d3-edge package in `./models/d3-edge`:

```bash
vllm-srun serve ./models/d3-edge --served-model-name vllm-sr/d3-edge \
  --device cuda:0 --host 127.0.0.1 --port 18143 --threads 14 \
  --offline --result-cache-entries 0 --load-attempts 1
```

Once `/v1/models` reports the recipe ready, run this smoke check in a second
terminal with `jq` and `curl`. Set `record` to the absolute path of the
companion JSON saved from this report's checkout. The command sends the first
recorded case and prints its answers. It fails on an HTTP error or if any of
the three expected answer types is missing.

```bash
(
  set -o pipefail
  record=/path/to/cuda-decision3-a100-80gb.json
  jq -ce '.workload.panel |
    {model: "vllm-sr/d3-edge", state: .texts[0], questions}' "$record" |
    curl --fail --silent --show-error --max-time 600 \
      -H 'Content-Type: application/json' --data-binary @- \
      http://127.0.0.1:18143/v1/systemone |
    jq -e '.answers | select(
      .domain.type == "choice" and
      .reasoning.type == "noul" and
      .difficulty.type == "score")'
)
```

For the full run, start with all 24 smoke cases described in **Workload**. Use
the first case for the repeat and post-long-input comparisons, and cases 0,
1, and 3 for the restart comparison.

The archived runner drives the full workload. It wraps the same serve
arguments with `server_probe.py`, which samples NVML and records the PyTorch
allocator counters and engine receipts from the serving process. The archive
includes the pinned download list and exact recorded commands. It is available
on request, and its SHA-256 is in the companion JSON. From the extracted archive,
using the same Python environment and a fresh experiment directory:

```bash
experiment_dir=/path/to/fresh-experiment
python download_models.py --root "$experiment_dir/models" \
  --lock models-lock.json --endpoint https://huggingface.co
python qualify.py --root "$experiment_dir"
python report.py "$experiment_dir"
```

The serving steps can be repeated with a matching software stack. Exact image
reproduction depends on access to the original provider environment.
