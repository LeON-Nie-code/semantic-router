"""Recompute the restart study from paired task totals and optional hash traces.

The historical prefix analysis adapts #5371 and 1krsandeep's #5588.
Neither the retrospective continuation check nor task outcomes are inputs
to a live routing decision.
"""

import argparse
import csv
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

BLOCK = 64
FLASH_THRESHOLD = 32_000
MAX_PROMPT = 256_000
TAIL_PROBABILITY = 0.05 / 4
MIN_BLOCKS = 4096 // BLOCK
OTHER = {"plus": "flash", "flash": "plus"}
PHASES = {"shared", "stay", "switch"}
CONTROLS = {"full_stay", "full_switch"}


def lead(blocks, seen):
    for index, block in enumerate(blocks):
        if block not in seen:
            return index
    return len(blocks)


def session(trace):
    """Compare the rolling reference (#5371) and running peak (#5588)."""
    if trace.get("block_size", BLOCK) != BLOCK:
        raise ValueError("expected 64-token blocks")
    calls = sorted(
        (
            r
            for r in trace["requests"]
            if r.get("type") != "subagent" and r.get("hash_ids")
        ),
        key=lambda r: r.get("t", 0),
    )
    seen = set()
    rolling = peak = 0
    for i, call in enumerate(calls):
        blocks = call["hash_ids"]
        n = len(blocks)
        cached = lead(blocks, seen)
        kinds = set()
        if i:
            prev = calls[i - 1]
            previous = prev["hash_ids"]
            broken = blocks[: len(previous)] != previous
            kinds.add("breaks" if broken else "ordinary")
            following = calls[i + 1]["hash_ids"] if i + 1 < len(calls) else []
            if n >= MIN_BLOCKS and lead(following, set(blocks)) >= 0.9 * n:
                if broken:
                    kinds.add("continued")
                if 2 * cached < n and call.get("model") == prev.get("model"):
                    if 2 * n <= rolling:
                        kinds.add("rolling")
                    if 2 * n <= peak:
                        kinds.add("peak")
        yield kinds, cached * BLOCK, (n - cached) * BLOCK
        if n >= MIN_BLOCKS:
            peak = max(peak, n)
            if 2 * n >= rolling or "rolling" in kinds:
                rolling = n
        seen.update(blocks)


def history(traces):
    prefixes = defaultdict(list)
    sessions = Counter()
    uncached = Counter()
    counts = Counter()
    for trace in traces:
        counts["sessions"] += 1
        found = set()
        for i, (kinds, cached, fresh) in enumerate(session(trace)):
            counts["turns"] += 1
            counts["overlap"] += {"rolling", "peak"} <= kinds
            if i:
                uncached["total"] += fresh
            found.update(kinds)
            for kind in kinds:
                prefixes[kind].append(cached)
                uncached[kind] += fresh
        sessions.update(found)
    return {
        "sessions": counts["sessions"],
        "turns": counts["turns"],
        "breaks": len(prefixes["breaks"]),
        "overlap": counts["overlap"],
        **{
            k: {
                "turns": len(prefixes[k]),
                "sessions": sessions[k],
                "median_cached": median(prefixes[k]) if prefixes[k] else None,
                "uncached_share": (
                    uncached[k] / uncached["total"] if uncached["total"] else None
                ),
            }
            for k in ("ordinary", "continued", "peak", "rolling")
        },
    }


def fee(row):
    """CNY per phase. Flash calls over 32k pay triple on all their tokens."""
    keys = ("prompt", "read", "write", "output")
    prompt, read, write, output = (int(row[k]) for k in keys)
    high, hits, writes, generated = (int(row.get("high_" + k, 0)) for k in keys)
    peak = int(row["max_prompt"])
    flash = row["model"] == "flash"
    if not 0 < peak <= min(MAX_PROMPT, prompt):
        raise ValueError("invalid peak prompt size")
    if (flash and peak > FLASH_THRESHOLD) != (high > 0) or (high and high < peak):
        raise ValueError("inconsistent long-request bucket")

    def units(total, cached, created, out):
        regular = total - cached - created
        if min(regular, cached, created, out) < 0:
            raise ValueError("inconsistent token counts")
        return regular + 0.1 * cached + 1.25 * created + 4 * out

    short = units(prompt - high, read - hits, write - writes, output - generated)
    long = units(high, hits, writes, generated)
    return ((0.2 if flash else 2) * short + 0.6 * long) / 1_000_000


def pairs(rows, resume):
    grouped = defaultdict(dict)
    for row in rows:
        task, origin, phase = row["task"], row["origin"], row["phase"]
        group = grouped[task, origin]
        if origin not in OTHER or not task:
            raise ValueError("expected a task and an origin model")
        expected = (
            OTHER[origin]
            if phase in ("switch", "full_switch", "resume_switch")
            else origin
        )
        if phase in group or row["model"] != expected:
            raise ValueError(f"{task}: duplicate phase or wrong backend for {phase}")
        group[phase] = row
    for (task, origin), group in grouped.items():
        expected = PHASES | {
            "resume_" + arm
            for arm in ("stay", "switch")
            if group.get(arm, {}).get("cohort") == "pilot"
            and group[arm]["limit"] == "1"
        }
        expected.update(group.keys() & {"summary_stay", "summary_switch"})
        if group.keys() not in (expected, expected | CONTROLS):
            raise ValueError(f"{task}: incomplete comparison")
        common = fee(group["shared"])
        outcomes = []
        costs = []
        for arm in ("stay", "switch"):
            result = group[arm]
            cost = common + fee(result)
            # A later summary belongs to this arm but uses the compaction model.
            if "summary_" + arm in group:
                cost += fee(group["summary_" + arm])
            if resume and "resume_" + arm in group:
                result = group["resume_" + arm]
                cost += fee(result)
            if result["solved"] not in ("0", "1"):
                raise ValueError(f"{task}: expected a binary verdict")
            outcomes.append(int(result["solved"]))
            costs.append(cost)
        yield origin, (*outcomes, *costs)


def upper(k, n):
    """One-sided exact binomial bound with 0.05/4 in each tail."""
    if k == n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(52):
        p = (lo + hi) / 2
        cdf = sum(math.comb(n, j) * p**j * (1 - p) ** (n - j) for j in range(k + 1))
        if cdf > TAIL_PROBABILITY:
            lo = p
        else:
            hi = p
    return hi


def direction(records):
    n = len(records)
    stay_only = sum(a > b for a, b, _, _ in records)
    switch_only = sum(a < b for a, b, _, _ in records)
    # Bound both discordant probabilities simultaneously, then subtract.
    low = 1 - upper(n - switch_only, n) - upper(stay_only, n)
    high = upper(switch_only, n) + upper(n - stay_only, n) - 1
    deltas = [d - c for _, _, c, d in records]
    rng = random.Random(5540)
    draws = sorted(sum(rng.choices(deltas, k=n)) / n for _ in range(10000))
    result = {
        "pairs": n,
        "both": sum(a and b for a, b, _, _ in records),
        "stay_only": stay_only,
        "switch_only": switch_only,
        "neither": sum(not a and not b for a, b, _, _ in records),
        "success_delta": (switch_only - stay_only) / n,
        "success_delta_ci": [low, high],
        "cost_delta": mean(deltas),
        "cost_delta_ci": [draws[249], draws[9749]],
    }
    for i, arm in enumerate(("stay", "switch")):
        solved = sum(x[i] for x in records)
        total = sum(x[i + 2] for x in records)
        result[arm + "_mean"] = total / n
        result[arm + "_per_solve"] = total / solved if solved else None
    return result


def report(rows, resume=False):
    by_origin = defaultdict(list)
    for origin, record in pairs(rows, resume):
        by_origin[origin].append(record)
    return {name: direction(records) for name, records in by_origin.items()}


def summarize(rows):
    cohorts = defaultdict(list)
    for row in rows:
        cohorts[row["cohort"]].append(row)
    result = {name: report(subset) for name, subset in cohorts.items()}
    if "pilot" in cohorts:
        result["pilot_with_resume"] = report(cohorts["pilot"], resume=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pairs", type=Path, default=Path(__file__).with_name("pairs.csv")
    )
    parser.add_argument("--traces", type=Path)
    args = parser.parse_args()
    with args.pairs.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    result = summarize(rows)
    first_read = defaultdict(list)
    boundaries = defaultdict(list)
    for row in rows:
        key = f'{row["cohort"]}_{row["phase"]}'
        if row["phase"] in {"stay", "switch"} | CONTROLS:
            first_read[key].append(int(row["first_read"]))
        if row.get("boundary_prompt"):
            boundaries[key].append(int(row["boundary_prompt"]))
    result["median_first_read"] = {
        phase: median(values) for phase, values in first_read.items()
    }
    result["median_boundary_prompt"] = {
        phase: median(values) for phase, values in boundaries.items()
    }
    if args.traces:
        with args.traces.open(encoding="utf-8") as file:
            result["history"] = history(map(json.loads, file))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
