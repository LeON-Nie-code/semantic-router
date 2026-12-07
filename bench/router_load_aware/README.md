# Load-aware balancing on two vLLM replicas

[#6871](https://github.com/vllm-project/semantic-router/issues/6871) compares `load_aware` and
`least_request` behind the standalone gateway. Each vLLM replica gets its own 48 GB RTX 4090 D. The earlier [GB10 run](https://github.com/vllm-project/semantic-router/issues/6871#issuecomment-7029301602)
used the same GPU for both replicas. This run keeps the earlier Router revision and gives each
replica a separate GPU.

## Setup

Use Linux with two NVIDIA GPUs, a driver compatible with vLLM 0.26.0, Python 3.13,
Go 1.25.5 and a C compiler. Allow 24 GiB for the KV cache on each GPU, plus model and runtime
memory. Run from the repository root.

```bash
export WORK="$(mktemp -d)"
bench/router_load_aware/setup.sh
GPU_A=0 GPU_B=1 bench/router_load_aware/run_matrix.sh "$WORK/results"
```

Setup builds the Router at
[`6f872159`](https://github.com/vllm-project/semantic-router/commit/6f8721590535524e0b4a4b90a70f448fd6c7828c),
the revision from [#4986](https://github.com/vllm-project/semantic-router/pull/4986) used in
the GB10 study. It also installs the pinned replay client and downloads the same 336
SemiAnalysis traces as [the KV tier study](../agent_kv_tier/README.md). The model is
`Qwen/Qwen3-0.6B` at `c1899de289a04d12100db370d81485cdf75e47ca`.

## Workload

Each arm starts fresh vLLM processes with 24 GiB of KV cache, prefix caching enabled, four
sequence slots per replica and 128K YaRN. The client caps replay at 32,000 context tokens,
starts at four users and ramps to at most 16 under a 60 s TTFT limit. Each policy runs for
10 minutes under each condition, twice, with the order reversed in the second round.
The two rounds used separate GPU pairs on the same Debian 13 host with NVIDIA driver
620.70.06.

- Uniform load uses only replay traffic.
- Uneven load also keeps eight direct requests in flight against the first replica. Each sends
  a 3,000-word prompt with a varying prefix and generates 1,024 tokens.

TTFT includes queue time in the replay client. The input-token column sums the trace input
counts of successful requests whose effective TTFT is at most 60 s. The client adjusts load
in response to TTFT, so these counts describe the replay completed within that limit.

```bash
"$WORK/.bench/bin/python" bench/router_load_aware/report.py \
  "$WORK/records" --collect "$WORK"/results/r[12]-*
"$WORK/.bench/bin/python" bench/router_load_aware/report.py "$WORK/records"
```

The compressed records include per-request timing and token counts, Router selections by replica,
five-second queue samples and final cache and fallback counters. The setup follows
[WUKUNTAI-0211's original benchmark](https://github.com/WUKUNTAI-0211/semantic-router/tree/issue-6871-load-aware-measurement/bench/router_load_aware).

## Results

| Round | Load | Policy | Requests | TTFT p50 (s) | TTFT p99 (s) | Input tokens within 60 s (M) | Router requests A / B | Mean waiting A / B | Telemetry picks / fallbacks |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | uniform | `least_request` | 1,033 | 0.25 | 15.36 | 8.94 | 599 / 434 | 0.35 / 1.39 | — |
| 1 | uniform | `load_aware` | 1,325 | 0.16 | 5.07 | 10.81 | 686 / 641 | 0.33 / 0.20 | 1,327 / 0 |
| 1 | uneven | `least_request` | 863 | 0.68 | 16.31 | 7.16 | 281 / 583 | 8.60 / 0.29 | — |
| 1 | uneven | `load_aware` | 945 | 0.90 | 11.61 | 7.93 | 128 / 818 | 5.79 / 1.37 | 946 / 0 |
| 2 | uniform | `least_request` | 1,301 | 0.17 | 6.46 | 10.59 | 634 / 667 | 0.54 / 0.49 | — |
| 2 | uniform | `load_aware` | 1,322 | 0.16 | 5.08 | 10.74 | 650 / 674 | 0.28 / 0.26 | 1,324 / 0 |
| 2 | uneven | `least_request` | 848 | 0.41 | 26.76 | 7.01 | 266 / 582 | 8.97 / 0.39 | — |
| 2 | uneven | `load_aware` | 922 | 0.88 | 13.10 | 7.49 | 120 / 802 | 5.52 / 1.21 | 922 / 0 |

The replay client completed 8,559 requests without an error, all within the 60 s TTFT limit.
The Router split comes from its access log. All 4,519 instrumented `load_aware` picks used
telemetry.

Under uneven load, `load_aware` reduced p99 from 16.31 to 11.61 s and from 26.76 to 13.10 s.
It carried 11% and 7% more input tokens, respectively. Median TTFT rose from 0.68 to 0.90 s
and from 0.41 to 0.88 s. The busier replica's mean waiting queue fell from 8.60 to 5.79
and from 8.97 to 5.52 requests as the Router sent more traffic to the other replica.

Under uniform load, p99 also fell in both runs, from 15.36 to 5.07 s and from 6.46 to 5.08 s.
The size of that gain varied between rounds.

For this workload, `load_aware` is a good opt-in when replicas receive uneven traffic and
tail latency matters more than median TTFT.
