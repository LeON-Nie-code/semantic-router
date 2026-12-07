"""Export replay records and summarize both Router policies."""

import argparse
import json
from collections import Counter
from pathlib import Path

import pandas as pd
import yaml

REQUEST_COLUMNS = [
    "user_id",
    "request_idx",
    "trace_id",
    "input_tokens",
    "output_tokens_actual",
    "ttft",
    "queue_time",
    "effective_ttft",
    "success",
]
PREFIX_METRICS = ("vllm:prefix_cache_queries_total", "vllm:prefix_cache_hits_total")
PICK_METRIC = "llm_upstream_load_aware_picks_total"


def router_split(raw):
    config = yaml.safe_load((raw / "router.yaml").read_text())
    backends = config["providers"]["models"][0]["backend_refs"]
    split = Counter()
    for line in (raw / "router.log").read_text().splitlines():
        if '"msg":"access"' in line:
            split[json.loads(line).get("upstream_host")] += 1
    return [split[backend["endpoint"]] for backend in backends]


def collect(raw_dirs, records):
    requests = []
    samples = []
    counters = {}
    for raw in sorted(raw_dirs):
        arm = raw.name
        requests.append(
            pd.read_csv(raw / "detailed_results.csv", usecols=REQUEST_COLUMNS).assign(
                arm=arm
            )
        )
        for line in (raw / "samples.txt").read_text().splitlines():
            timestamp, source, metric, value = line.split()
            samples.append((arm, timestamp, source, metric, value))
        counters[arm] = {
            "router_requests_by_replica": router_split(raw),
            "load_aware_picks": {
                line.split('outcome="', 1)[1].split('"', 1)[0]: int(
                    float(line.rsplit(" ", 1)[-1])
                )
                for line in (raw / "router.metrics").read_text().splitlines()
                if line.startswith(PICK_METRIC + "{")
            },
            "prefix_cache_by_replica": [
                {
                    line.split("{", 1)[0]: int(float(line.rsplit(" ", 1)[-1]))
                    for line in (raw / f"replica{index}.metrics")
                    .read_text()
                    .splitlines()
                    if line.startswith(PREFIX_METRICS)
                }
                for index in (1, 2)
            ],
        }
    records.mkdir(parents=True, exist_ok=True)
    pd.concat(requests).to_csv(records / "requests.csv.gz", index=False)
    pd.DataFrame(
        samples, columns=["arm", "timestamp", "source", "metric", "value"]
    ).to_csv(records / "samples.csv.gz", index=False)
    (records / "counters.json").write_text(json.dumps(counters, indent=2) + "\n")


def summarize(records, limit):
    requests = pd.read_csv(records / "requests.csv.gz")
    samples = pd.read_csv(records / "samples.csv.gz")
    counters = json.loads((records / "counters.json").read_text())
    queues = samples[samples.metric == "vllm:num_requests_waiting"]
    waiting = queues.groupby(["arm", "source"]).value.mean()
    rows = []
    for name, arm in requests.groupby("arm"):
        completed = arm[arm.success]
        ttft = completed.effective_ttft
        rows.append(
            {
                "arm": name,
                "successful": len(completed),
                "failed": len(arm) - len(completed),
                "ttft_p50_s": round(ttft.quantile(0.5), 3),
                "ttft_p99_s": round(ttft.quantile(0.99), 3),
                "input_tokens_within_limit": int(
                    completed.loc[ttft <= limit, "input_tokens"].sum()
                ),
                "input_tokens_total": int(completed.input_tokens.sum()),
                "mean_waiting_by_replica": [
                    round(waiting.loc[(name, replica)], 2)
                    for replica in ("replica1", "replica2")
                ],
                **counters[name],
            }
        )
    return {"ttft_limit_s": limit, "arms": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--collect", type=Path, nargs="+", metavar="ARM")
    parser.add_argument("--ttft-limit", type=float, default=60)
    args = parser.parse_args()
    if args.collect:
        collect(args.collect, args.records)
    print(
        json.dumps(summarize(args.records, args.ttft_limit), indent=2, allow_nan=False)
    )


if __name__ == "__main__":
    main()
