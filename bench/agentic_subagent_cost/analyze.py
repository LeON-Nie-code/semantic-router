"""Analyze agentic subagent cost runs and compare arms."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

SCHEMA = "recipe-lab-agentic-subagent-cost-v1"
DEFAULT_LIST_PRICE_PER_MILLION = (3.0, 15.0)
LIST_PRICE_PER_MILLION = {
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.1, 0.5),
}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read JSONL records from path, skipping malformed lines."""
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def parse_model_usage(model_usage: str | dict[str, Any] | None) -> tuple[int, int]:
    """Parse model_usage from string 'in=100,out=50' or dict format.

    Args:
        model_usage: Either a string header "in=X,out=Y" or dict {"input_tokens": X, "output_tokens": Y}

    Returns:
        Tuple of (input_tokens, output_tokens)
    """
    if not model_usage:
        return (0, 0)

    if isinstance(model_usage, dict):
        return (model_usage.get("input_tokens", 0), model_usage.get("output_tokens", 0))

    if isinstance(model_usage, str):
        # Parse "in=100,out=50" format
        try:
            parts = model_usage.split(",")
            input_tok = 0
            output_tok = 0
            for part in parts:
                if "=" in part:
                    key, val = part.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    if key == "in":
                        input_tok = int(val)
                        if input_tok < 0:
                            return (0, 0)
                    elif key == "out":
                        output_tok = int(val)
                        if output_tok < 0:
                            return (0, 0)
            return (input_tok, output_tok)
        except (ValueError, AttributeError):
            return (0, 0)

    return (0, 0)


def normalize_cost(cost: str | float | None) -> float | None:
    """Normalize cost from string or numeric format to float."""
    if cost is None:
        return None
    try:
        return float(cost)
    except (ValueError, TypeError):
        return None


def is_within(path: str, root: Path) -> bool:
    """Return whether a recorded child write targets the task checkout."""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def list_price_rates(model: str | None) -> tuple[float, float]:
    """Return input and output USD per million tokens for a selected model."""
    if model:
        rates = LIST_PRICE_PER_MILLION.get(model)
        if rates is not None:
            return rates
    return DEFAULT_LIST_PRICE_PER_MILLION


def extract_trial_from_path(run_dir: Path) -> str | None:
    """Extract trial identifier from path like 'control-trial-01' or 'treatment-trial-02'."""
    for part in reversed(run_dir.parts):
        match = re.fullmatch(r"trial-(\d+)", part)
        if match:
            return match.group(1)
        match = re.search(r"trial-(\d+)", part)
        if match:
            return match.group(1)
    return None


def collapse_journal_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Collapse duplicate journal rows by request_id, keeping final outcome."""
    by_request: dict[str, dict[str, Any]] = {}
    for row in rows:
        req_id = row.get("request_id")
        if not req_id:
            continue
        # Keep the row with response_status (final) over initial
        if req_id not in by_request or row.get("response_status") is not None:
            by_request[req_id] = row
    return by_request


def summarize_run(run_dir: Path, parent_model: str | None = None) -> dict[str, Any]:
    """Summarize a single run directory.

    Args:
        run_dir: Path to the run directory containing results/, requests/, replays/, transcripts/, judge-results.jsonl
        parent_model: Expected parent/main model (optional)

    Returns:
        Dictionary with schema, run_id, trial, tasks list
    """
    results_dir = run_dir / "results"
    requests_dir = run_dir / "requests"
    replays_dir = run_dir / "replays"
    transcripts_dir = run_dir / "transcripts"
    judge_path = run_dir / "judge-results.jsonl"

    # Extract trial from path
    trial = extract_trial_from_path(run_dir)

    # Generate run_id from basename hash to avoid leaking absolute paths
    run_id = hashlib.sha256(run_dir.name.encode()).hexdigest()[:16]

    # Load judge results
    judge_records = read_jsonl(judge_path)
    judge_by_instance = {
        str(record.get("instance_id") or record["case_id"]): record
        for record in judge_records
    }

    # Load transcript manifest
    manifest_path = transcripts_dir / "manifest.json"
    manifest = {}
    if manifest_path.is_file():
        with manifest_path.open(encoding="utf-8") as f:
            manifest = json.load(f)

    # Find all result files
    if not results_dir.is_dir():
        return {"schema": SCHEMA, "run_id": run_id, "trial": trial, "tasks": []}

    tasks = []
    for result_file in sorted(results_dir.glob("*.json")):
        with result_file.open(encoding="utf-8") as f:
            result = json.load(f)

        instance_id = result["instance_id"]

        # Load journal
        journal_path = requests_dir / f"{instance_id}.jsonl"
        journal_rows = read_jsonl(journal_path)
        journal_by_req = {
            request_id: row
            for request_id, row in collapse_journal_rows(journal_rows).items()
            if row.get("request_class") != "auxiliary"
            and "/count_tokens" not in str(row.get("path", ""))
        }

        # Load Replay records from <run>/replays/<instance_id>.jsonl
        replay_path = replays_dir / f"{instance_id}.jsonl"
        replay_rows = read_jsonl(replay_path)
        replay_by_req = {r["request_id"]: r for r in replay_rows if "request_id" in r}

        # Join journal and Replay
        evidence_errors = []
        router_cost_usd = 0.0
        router_cost_complete = True
        list_price_cost_usd = 0.0
        # Require exact request-id set equality
        replay_complete = (
            set(journal_by_req.keys()) == set(replay_by_req.keys())
            and len(journal_by_req) > 0
        )

        selected_models_by_agent: dict[str, list[str]] = {}
        task_errors = []
        list_price_complete = True

        main_request_count = 0
        subagent_request_count = 0

        for req_id, journal in journal_by_req.items():
            agent = journal.get("agent", "unknown")
            agent_id = journal.get("agent_header") or agent
            selected_model = journal.get("selected_model")
            journal_cost = journal.get("cost_usd")
            journal_cost_normalized = normalize_cost(journal_cost)

            # Count requests
            if agent == "main":
                main_request_count += 1
            else:
                subagent_request_count += 1

            # Track selected models per agent
            if agent_id not in selected_models_by_agent:
                selected_models_by_agent[agent_id] = []
            if (
                selected_model
                and selected_model not in selected_models_by_agent[agent_id]
            ):
                selected_models_by_agent[agent_id].append(selected_model)

            # Check Replay presence
            if req_id not in replay_by_req:
                replay_complete = False
                router_cost_complete = False
                continue

            replay = replay_by_req[req_id]
            replay_model = replay.get("selected_model")
            replay_cost = replay.get("actual_cost", replay.get("cost_usd"))
            replay_cost_normalized = normalize_cost(replay_cost)

            # Check evidence agreement
            if selected_model != replay_model:
                evidence_errors.append(
                    f"Request {req_id}: journal model {selected_model} != Replay model {replay_model}"
                )

            if (
                journal_cost_normalized is not None
                and replay_cost_normalized is not None
                and journal_cost_normalized != replay_cost_normalized
            ):
                evidence_errors.append(
                    f"Request {req_id}: journal cost {journal_cost_normalized} != Replay cost {replay_cost_normalized}"
                )

            # Check if Router cost is missing from both sources
            if journal_cost_normalized is None and replay_cost_normalized is None:
                evidence_errors.append(
                    f"Request {req_id}: Router cost missing in both journal and Replay"
                )
                router_cost_complete = False

            # Accumulate Router cost from Replay (actual billed cost)
            model_usage = journal.get("model_usage")
            if replay_cost_normalized is not None:
                router_cost_usd += replay_cost_normalized
            else:
                router_cost_complete = False

            # Compute standardized list-price cost with the selected model's rates.
            replay_usage = {
                "input_tokens": replay.get("prompt_tokens"),
                "output_tokens": replay.get("completion_tokens"),
            }
            if any(value is not None for value in replay_usage.values()):
                input_tok, output_tok = parse_model_usage(replay_usage)
            else:
                input_tok, output_tok = parse_model_usage(model_usage)
            if input_tok > 0 or output_tok > 0:
                input_rate, output_rate = list_price_rates(
                    replay_model or selected_model
                )
                list_price_cost_usd += (
                    input_tok * input_rate / 1_000_000
                    + output_tok * output_rate / 1_000_000
                )
            else:
                list_price_complete = False

        # Check agent model protection
        agent_protection_ok = True

        # Check if main agent has any model evidence
        if (
            "main" not in selected_models_by_agent
            or len(selected_models_by_agent.get("main", [])) == 0
        ):
            task_errors.append("Main agent has no model evidence")
            agent_protection_ok = False

        for agent_id, models in selected_models_by_agent.items():
            if len(models) == 0:
                task_errors.append(f"Agent {agent_id} has no model evidence")
                agent_protection_ok = False
            elif len(models) > 1:
                task_errors.append(f"Agent {agent_id} used multiple models: {models}")
                agent_protection_ok = False

        # Check main agent uses parent model
        if parent_model:
            main_models = selected_models_by_agent.get("main", [])
            if main_models and parent_model not in main_models:
                task_errors.append(
                    f"Main agent used {main_models} instead of parent model {parent_model}"
                )
                agent_protection_ok = False

        subagent_models = sorted(
            {
                model
                for agent_id, models in selected_models_by_agent.items()
                if agent_id != "main"
                for model in models
            }
        )

        # Cost complete only if Replay complete, no evidence errors, journal has rows, and list-price complete
        cost_complete = (
            replay_complete
            and router_cost_complete
            and len(evidence_errors) == 0
            and len(journal_by_req) > 0
            and list_price_complete
        )
        if not router_cost_complete:
            router_cost_usd = None

        # Analyze transcript using the real API
        from recipe_lab.eval.agentic_transcript import analyze_parent_transcript

        subagent_count = 0
        subagent_types: Counter[str] = Counter()
        verdicts: Counter[str] = Counter()
        qualified_builder_verdicts: Counter[str] = Counter()
        eligible = False
        repo_root = run_dir / "tasks" / instance_id

        # Find parent transcript files from manifest
        sessions = manifest.get("sessions", [])
        for session in sessions:
            if session.get("instance_id") == instance_id:
                for file_entry in session.get("files", []):
                    if isinstance(file_entry, str):
                        filename = file_entry
                    elif isinstance(file_entry, dict):
                        filename = file_entry.get("path")
                    else:
                        filename = None
                    if not isinstance(filename, str):
                        continue
                    if (
                        filename.endswith(".jsonl")
                        and "/subagents/" not in filename
                        and "/" not in filename
                    ):
                        transcript_file = transcripts_dir / instance_id / filename
                        if transcript_file.is_file():
                            analyzed = analyze_parent_transcript(transcript_file)
                            delegations = analyzed.get("delegations", [])
                            subagent_count += len(delegations)
                            for deleg in delegations:
                                agent_type_val = deleg.get("agent_type", "unknown")
                                subagent_types[agent_type_val] += 1
                                verdict = deleg.get("verdict", "unknown")
                                verdicts[verdict] += 1
                                qualified_builder = (
                                    deleg.get("agent_type") == "general-purpose"
                                    and deleg.get("correlation") == "exact"
                                    and any(
                                        is_within(path, repo_root)
                                        for path in deleg.get("child_write_paths", [])
                                    )
                                )
                                if qualified_builder:
                                    eligible = True
                                    qualified_builder_verdicts[verdict] += 1
                            break

        # Judge success (None if missing)
        judge = judge_by_instance.get(instance_id)
        success = judge.get("correct") if judge else None

        task_summary = {
            "instance_id": instance_id,
            "success": success,
            "wall_s": result.get("seconds", 0.0),
            "router_cost_usd": router_cost_usd,
            "list_price_cost_usd": list_price_cost_usd,
            "cost_complete": cost_complete,
            "list_price_complete": list_price_complete,
            "replay_complete": replay_complete,
            "evidence_errors": evidence_errors,
            "task_errors": task_errors,
            "main_request_count": main_request_count,
            "subagent_request_count": subagent_request_count,
            "subagent_count": subagent_count,
            "subagent_types": dict(subagent_types),
            "verdicts": dict(verdicts),
            "qualified_builder_verdicts": dict(qualified_builder_verdicts),
            "rework_count": verdicts.get("reworked", 0),
            "kept_count": verdicts.get("kept", 0),
            "verified_count": verdicts.get("verified", 0),
            "unknown_count": verdicts.get("unknown", 0),
            "selected_models_by_agent": selected_models_by_agent,
            "subagent_models": subagent_models,
            "agent_protection_ok": agent_protection_ok,
            "eligible": eligible,
        }

        tasks.append(task_summary)

    return {"schema": SCHEMA, "run_id": run_id, "trial": trial, "tasks": tasks}


def bootstrap_ci(
    values: Sequence[float], n_resamples: int = 10000, seed: int = 12345
) -> tuple[float, float]:
    """Compute 95% bootstrap confidence interval for the mean.

    Args:
        values: Sample values
        n_resamples: Number of bootstrap resamples
        seed: Random seed for reproducibility

    Returns:
        Tuple of (lower, upper) 95% CI bounds
    """
    if not values:
        return (0.0, 0.0)

    rng = random.Random(seed)
    means = []
    n = len(values)
    for _ in range(n_resamples):
        resample = [values[rng.randint(0, n - 1)] for _ in range(n)]
        means.append(sum(resample) / n)

    means.sort()
    lower_idx = int(0.025 * n_resamples)
    upper_idx = int(0.975 * n_resamples)
    return (means[lower_idx], means[upper_idx])


def plan_pairs_and_scenario(
    plan_path: Path,
) -> tuple[set[tuple[str, str]], dict[str, Any]]:
    """Load the complete planned pair set and sanitized scenario metadata."""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    tasks = plan.get("tasks")
    trials = plan.get("trials")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("study plan tasks must be a non-empty list")
    if not all(isinstance(task, str) and task for task in tasks):
        raise ValueError("study plan tasks must be non-empty strings")
    if len(set(tasks)) != len(tasks):
        raise ValueError("study plan tasks must be unique")
    if isinstance(trials, bool) or not isinstance(trials, int) or trials <= 0:
        raise ValueError("study plan trials must be a positive integer")

    expected_pairs = {
        (task, f"{trial:02d}") for task in tasks for trial in range(1, trials + 1)
    }
    schedule = plan.get("schedule")
    if schedule is not None:
        if not isinstance(schedule, list):
            raise ValueError("study plan schedule must be a list")
        scheduled_pairs = {
            (entry.get("task"), f"{entry.get('trial'):02d}")
            for entry in schedule
            if isinstance(entry, dict) and isinstance(entry.get("trial"), int)
        }
        if scheduled_pairs != expected_pairs:
            raise ValueError("study plan schedule does not match tasks and trials")

    scenario = {
        "seed": plan.get("seed"),
        "task_count": len(tasks),
        "trials": trials,
        "planned_pair_count": len(expected_pairs),
        "study_tasks_file_sha256": plan.get("study_tasks_file_sha256"),
        "parent_model": plan.get("parent_model"),
        "cheap_model": plan.get("cheap_model"),
        "control_target_hash": plan.get("control_target_hash"),
        "treatment_target_hash": plan.get("treatment_target_hash"),
    }
    return expected_pairs, scenario


def compare_study(
    control_dirs: Sequence[Path],
    treatment_dirs: Sequence[Path],
    output: Path,
    seed: int = 12345,
    parent_model: str | None = None,
    control_subagent_model: str | None = None,
    treatment_subagent_model: str | None = None,
    expected_pairs: set[tuple[str, str]] | None = None,
    scenario: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare control and treatment arms with paired analysis.

    Args:
        control_dirs: Paths to control run directories
        treatment_dirs: Paths to treatment run directories
        output: Path to write comparison JSON
        seed: Random seed for bootstrap
        parent_model: Expected parent model
        control_subagent_model: Expected control subagent model
        treatment_subagent_model: Expected treatment subagent model
        expected_pairs: Complete planned (instance_id, trial) set
        scenario: Sanitized study metadata included with the comparison

    Returns:
        Comparison dictionary with schema, paired metrics, and bootstrap CIs
    """
    # Summarize all runs
    control_summaries = [summarize_run(d, parent_model) for d in control_dirs]
    treatment_summaries = [summarize_run(d, parent_model) for d in treatment_dirs]

    # Collect tasks by (instance_id, trial)
    control_tasks_by_key: dict[tuple[str, str | None], dict[str, Any]] = {}
    for summary in control_summaries:
        trial = summary["trial"]
        for task in summary["tasks"]:
            key = (task["instance_id"], trial)
            control_tasks_by_key[key] = task

    treatment_tasks_by_key: dict[tuple[str, str | None], dict[str, Any]] = {}
    for summary in treatment_summaries:
        trial = summary["trial"]
        for task in summary["tasks"]:
            key = (task["instance_id"], trial)
            treatment_tasks_by_key[key] = task

    # Pair tasks. One-sided runs stay visible as exclusions.
    paired_tasks = []
    excluded_pairs = []
    for key in sorted(set(control_tasks_by_key) | set(treatment_tasks_by_key)):
        instance_id, trial = key
        control_task = control_tasks_by_key.get(key)
        treatment_task = treatment_tasks_by_key.get(key)

        exclusion_reasons = {}
        if control_task is None:
            exclusion_reasons["control"] = "missing run"
        elif not control_task.get("eligible"):
            exclusion_reasons["control"] = "delegation evidence ineligible"
        elif not control_task.get("cost_complete"):
            exclusion_reasons["control"] = "cost evidence incomplete"
        elif control_task.get("success") is None:
            exclusion_reasons["control"] = "judge evidence incomplete"
        elif not control_task.get("agent_protection_ok"):
            exclusion_reasons["control"] = "agent model protection incomplete"
        elif control_subagent_model is not None and control_task.get(
            "subagent_models"
        ) != [control_subagent_model]:
            exclusion_reasons["control"] = "unexpected subagent model"

        if treatment_task is None:
            exclusion_reasons["treatment"] = "missing run"
        elif not treatment_task.get("eligible"):
            exclusion_reasons["treatment"] = "delegation evidence ineligible"
        elif not treatment_task.get("cost_complete"):
            exclusion_reasons["treatment"] = "cost evidence incomplete"
        elif treatment_task.get("success") is None:
            exclusion_reasons["treatment"] = "judge evidence incomplete"
        elif not treatment_task.get("agent_protection_ok"):
            exclusion_reasons["treatment"] = "agent model protection incomplete"
        elif treatment_subagent_model is not None and treatment_task.get(
            "subagent_models"
        ) != [treatment_subagent_model]:
            exclusion_reasons["treatment"] = "unexpected subagent model"

        if exclusion_reasons:
            excluded_pairs.append(
                {
                    "instance_id": instance_id,
                    "trial": trial,
                    "control": exclusion_reasons.get("control"),
                    "treatment": exclusion_reasons.get("treatment"),
                }
            )
            continue

        assert control_task is not None
        assert treatment_task is not None
        paired_tasks.append(
            {
                "instance_id": instance_id,
                "trial": trial,
                "control_success": control_task["success"],
                "treatment_success": treatment_task["success"],
                "control_cost": control_task["router_cost_usd"],
                "treatment_cost": treatment_task["router_cost_usd"],
                "control_list_price": control_task["list_price_cost_usd"],
                "treatment_list_price": treatment_task["list_price_cost_usd"],
                "control_wall_s": control_task["wall_s"],
                "treatment_wall_s": treatment_task["wall_s"],
                "control_qualified_builder_verdicts": control_task[
                    "qualified_builder_verdicts"
                ],
                "treatment_qualified_builder_verdicts": treatment_task[
                    "qualified_builder_verdicts"
                ],
            }
        )

    # Compute aggregates
    n_pairs = len(paired_tasks)
    if n_pairs == 0:
        aggregates = {
            "n_pairs": 0,
            "success_delta": None,
            "success_delta_ci": (None, None),
            "cost_ratio": None,
            "cost_ratio_ci": (None, None),
            "list_price_cost_ratio": None,
            "list_price_cost_ratio_ci": (None, None),
            "wall_time_ratio": None,
            "wall_time_ratio_ci": (None, None),
            "cost_per_solved_control": None,
            "cost_per_solved_treatment": None,
        }
        cost_ratio_ci = (None, None)
        success_delta_ci = (None, None)
        success_delta = None
    else:
        # Success delta
        control_successes = sum(1 for p in paired_tasks if p["control_success"] is True)
        treatment_successes = sum(
            1 for p in paired_tasks if p["treatment_success"] is True
        )
        success_delta = (treatment_successes - control_successes) / n_pairs * 100

        # Cost ratio
        control_total_cost = sum(p["control_cost"] for p in paired_tasks)
        treatment_total_cost = sum(p["treatment_cost"] for p in paired_tasks)
        cost_ratio = (
            treatment_total_cost / control_total_cost
            if control_total_cost > 0
            else None
        )

        # List-price cost ratio
        control_total_list_price = sum(p["control_list_price"] for p in paired_tasks)
        treatment_total_list_price = sum(
            p["treatment_list_price"] for p in paired_tasks
        )
        list_price_cost_ratio = (
            treatment_total_list_price / control_total_list_price
            if control_total_list_price > 0
            else None
        )

        # Wall time ratio
        control_total_wall = sum(p["control_wall_s"] for p in paired_tasks)
        treatment_total_wall = sum(p["treatment_wall_s"] for p in paired_tasks)
        wall_time_ratio = (
            treatment_total_wall / control_total_wall
            if control_total_wall > 0
            else None
        )

        # Cost per solved
        cost_per_solved_control = (
            control_total_cost / control_successes if control_successes > 0 else None
        )
        cost_per_solved_treatment = (
            treatment_total_cost / treatment_successes
            if treatment_successes > 0
            else None
        )

        # Paired trials from one task are correlated, so resample task clusters.
        tasks_by_instance: dict[str, list[dict[str, Any]]] = {}
        for pair in paired_tasks:
            tasks_by_instance.setdefault(pair["instance_id"], []).append(pair)
        task_ids = sorted(tasks_by_instance)

        rng = random.Random(seed)
        success_deltas = []
        cost_ratios = []
        list_price_ratios = []
        wall_time_ratios = []
        for _ in range(10000):
            sampled_tasks = [
                task_ids[rng.randrange(len(task_ids))] for _ in range(len(task_ids))
            ]
            resample = [
                pair for task_id in sampled_tasks for pair in tasks_by_instance[task_id]
            ]
            sample_size = len(resample)
            ctrl_successes = sum(
                1 for pair in resample if pair["control_success"] is True
            )
            trt_successes = sum(
                1 for pair in resample if pair["treatment_success"] is True
            )
            success_deltas.append((trt_successes - ctrl_successes) / sample_size * 100)

            ctrl_cost = sum(pair["control_cost"] for pair in resample)
            trt_cost = sum(pair["treatment_cost"] for pair in resample)
            if ctrl_cost > 0:
                cost_ratios.append(trt_cost / ctrl_cost)

            ctrl_list_price = sum(pair["control_list_price"] for pair in resample)
            trt_list_price = sum(pair["treatment_list_price"] for pair in resample)
            if ctrl_list_price > 0:
                list_price_ratios.append(trt_list_price / ctrl_list_price)

            ctrl_wall = sum(pair["control_wall_s"] for pair in resample)
            trt_wall = sum(pair["treatment_wall_s"] for pair in resample)
            if ctrl_wall > 0:
                wall_time_ratios.append(trt_wall / ctrl_wall)

        def percentile_ci(values: list[float]) -> tuple[float | None, float | None]:
            if not values:
                return (None, None)
            values.sort()
            return (
                values[int(0.025 * len(values))],
                values[int(0.975 * len(values))],
            )

        success_delta_ci = percentile_ci(success_deltas)
        cost_ratio_ci = percentile_ci(cost_ratios)
        list_price_cost_ratio_ci = percentile_ci(list_price_ratios)
        wall_time_ratio_ci = percentile_ci(wall_time_ratios)

        aggregates = {
            "n_pairs": n_pairs,
            "success_delta": success_delta,
            "success_delta_ci": success_delta_ci,
            "cost_ratio": cost_ratio,
            "cost_ratio_ci": cost_ratio_ci,
            "list_price_cost_ratio": list_price_cost_ratio,
            "list_price_cost_ratio_ci": list_price_cost_ratio_ci,
            "wall_time_ratio": wall_time_ratio,
            "wall_time_ratio_ci": wall_time_ratio_ci,
            "cost_per_solved_control": cost_per_solved_control,
            "cost_per_solved_treatment": cost_per_solved_treatment,
        }

    evaluated_keys = {(pair["instance_id"], pair["trial"]) for pair in paired_tasks}
    evaluated_control_tasks = [
        task
        for summary in control_summaries
        for task in summary["tasks"]
        if (task["instance_id"], summary["trial"]) in evaluated_keys
    ]
    evaluated_treatment_tasks = [
        task
        for summary in treatment_summaries
        for task in summary["tasks"]
        if (task["instance_id"], summary["trial"]) in evaluated_keys
    ]

    # Total delegation counts
    total_delegations_control = sum(
        task["subagent_count"] for task in evaluated_control_tasks
    )
    total_delegations_treatment = sum(
        task["subagent_count"] for task in evaluated_treatment_tasks
    )

    # Total delegation types
    total_types_control: Counter[str] = Counter()
    for task in evaluated_control_tasks:
        total_types_control.update(task["subagent_types"])

    total_types_treatment: Counter[str] = Counter()
    for task in evaluated_treatment_tasks:
        total_types_treatment.update(task["subagent_types"])

    # Total verdicts
    total_verdicts_control: Counter[str] = Counter()
    for task in evaluated_control_tasks:
        total_verdicts_control.update(task["verdicts"])

    total_verdicts_treatment: Counter[str] = Counter()
    for task in evaluated_treatment_tasks:
        total_verdicts_treatment.update(task["verdicts"])

    qualified_builder_verdicts_control: Counter[str] = Counter()
    for task in evaluated_control_tasks:
        qualified_builder_verdicts_control.update(task["qualified_builder_verdicts"])

    qualified_builder_verdicts_treatment: Counter[str] = Counter()
    for task in evaluated_treatment_tasks:
        qualified_builder_verdicts_treatment.update(task["qualified_builder_verdicts"])

    actual_pairs = {(pair["instance_id"], pair["trial"]) for pair in paired_tasks}
    normalized_expected = (
        {(instance_id, str(trial)) for instance_id, trial in expected_pairs}
        if expected_pairs is not None
        else None
    )
    missing_planned_pairs = (
        sorted(normalized_expected - actual_pairs)
        if normalized_expected is not None
        else []
    )
    planned_pairs_complete = (
        normalized_expected is not None
        and not missing_planned_pairs
        and not excluded_pairs
    )

    # Compute recommendation gates
    cost_savings_eligible = False
    if cost_ratio_ci and cost_ratio_ci[1] is not None:
        cost_savings_eligible = cost_ratio_ci[1] < 0.80

    # Rework rate in treatment arm
    total_treatment_builders = sum(qualified_builder_verdicts_treatment.values())
    treatment_rework = qualified_builder_verdicts_treatment.get("reworked", 0)
    rework_rate = (
        (treatment_rework / total_treatment_builders * 100)
        if total_treatment_builders > 0
        else 0
    )
    rework_acceptable = rework_rate <= 20.0

    # Unknown rate in treatment arm
    treatment_unknown = qualified_builder_verdicts_treatment.get("unknown", 0)
    unknown_rate = (
        (treatment_unknown / total_treatment_builders * 100)
        if total_treatment_builders > 0
        else 0
    )
    study_conclusive = unknown_rate <= 20.0

    # Success non-inferiority (margin -5 percentage points)
    success_non_inferior = (
        success_delta_ci[0] is not None and success_delta_ci[0] >= -5.0
    )

    # Overall recommendation
    default_routing_safe = (
        cost_savings_eligible
        and rework_acceptable
        and study_conclusive
        and success_non_inferior
        and planned_pairs_complete
    )

    recommendation = {
        "cost_savings_eligible": cost_savings_eligible,
        "rework_acceptable": rework_acceptable,
        "study_conclusive": study_conclusive,
        "success_non_inferior": success_non_inferior,
        "planned_pairs_complete": planned_pairs_complete,
        "default_routing_safe": default_routing_safe,
    }
    safe_scenario = {
        "seed": None if scenario is None else scenario.get("seed"),
        "task_count": None if scenario is None else scenario.get("task_count"),
        "trials": None if scenario is None else scenario.get("trials"),
        "planned_pair_count": (
            len(normalized_expected) if normalized_expected is not None else None
        ),
        "study_tasks_file_sha256": (
            None if scenario is None else scenario.get("study_tasks_file_sha256")
        ),
        "parent_model": parent_model,
        "control_subagent_model": control_subagent_model,
        "treatment_subagent_model": treatment_subagent_model,
        "control_target_hash": (
            None if scenario is None else scenario.get("control_target_hash")
        ),
        "treatment_target_hash": (
            None if scenario is None else scenario.get("treatment_target_hash")
        ),
    }

    comparison = {
        "schema": SCHEMA,
        "scenario": safe_scenario,
        "list_price_cost_ratio": aggregates.get("list_price_cost_ratio"),
        "list_price_cost_ratio_ci": aggregates.get("list_price_cost_ratio_ci"),
        "paired_tasks": paired_tasks,
        "excluded_pairs": excluded_pairs,
        "aggregates": aggregates,
        "recommendation": recommendation,
        "total_delegations_control": total_delegations_control,
        "total_delegations_treatment": total_delegations_treatment,
        "total_types_control": dict(total_types_control),
        "total_types_treatment": dict(total_types_treatment),
        "total_verdicts_control": dict(total_verdicts_control),
        "total_verdicts_treatment": dict(total_verdicts_treatment),
        "qualified_builder_verdicts_control": dict(qualified_builder_verdicts_control),
        "qualified_builder_verdicts_treatment": dict(
            qualified_builder_verdicts_treatment
        ),
        "missing_planned_pairs": [
            {"instance_id": instance_id, "trial": trial}
            for instance_id, trial in missing_planned_pairs
        ],
    }

    # Write to output
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as f:
        json.dump(comparison, f, indent=2)
        f.write("\n")

    return comparison


def main(argv: list[str] | None = None) -> int:
    """Run the paired analysis from recorded run directories."""
    parser = argparse.ArgumentParser(description="Compare paired subagent study arms")
    parser.add_argument(
        "--control-dir",
        action="append",
        required=True,
        help="Control run directory; repeat for each trial",
    )
    parser.add_argument(
        "--treatment-dir",
        action="append",
        required=True,
        help="Treatment run directory; repeat for each trial",
    )
    parser.add_argument("--output", required=True, help="Comparison JSON output")
    parser.add_argument("--plan", help="Study plan JSON used to derive expected pairs")
    parser.add_argument("--seed", type=int, default=12345, help="Bootstrap seed")
    parser.add_argument("--parent-model", help="Expected parent model")
    parser.add_argument("--control-subagent-model", help="Expected control child model")
    parser.add_argument(
        "--treatment-subagent-model",
        help="Expected treatment child model",
    )
    args = parser.parse_args(argv)

    expected_pairs = None
    scenario = None
    if args.plan:
        expected_pairs, scenario = plan_pairs_and_scenario(Path(args.plan))

    compare_study(
        control_dirs=[Path(path) for path in args.control_dir],
        treatment_dirs=[Path(path) for path in args.treatment_dir],
        output=Path(args.output),
        seed=args.seed,
        parent_model=args.parent_model,
        control_subagent_model=args.control_subagent_model,
        treatment_subagent_model=args.treatment_subagent_model,
        expected_pairs=expected_pairs,
        scenario=scenario,
    )
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
