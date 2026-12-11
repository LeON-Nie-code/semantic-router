"""Study runner and spend guard."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from recipe_lab.adapters import router_replay

SCHEMA = "recipe-lab-agentic-subagent-cost-v1"
DEFAULT_SYSTEM_PROMPT = (
    "You are Claude Code. Follow the user instruction exactly. Use the Agent "
    "tool for delegated work, obey the file-edit constraints, and stop when "
    "the requested work is complete."
)
DEFAULT_CLIENT_ENV = "CLAUDE_CODE_DISABLE_THINKING=1"
GENERAL_PURPOSE_DELEGATION_PROMPT = (
    "Use exactly one general-purpose subagent for this task. "
    "Delegate every repository file edit to that subagent and require it to use its Write "
    "or Edit tool. After the subagent returns, inspect and test the result. "
    "You may repair remaining gaps directly when needed. "
    "The original issue follows unchanged.\n\n"
)


def with_delegation_requirement(
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Prefix the fixed builder requirement without changing the source issue."""
    prepared: list[dict[str, Any]] = []
    for idx, record in enumerate(records):
        problem = record.get("problem_statement")
        if not isinstance(problem, str) or not problem.strip():
            raise ValueError(
                f"task record {idx} problem_statement must be a non-empty string"
            )
        study_record = dict(record)
        study_record["problem_statement"] = GENERAL_PURPOSE_DELEGATION_PROMPT + problem
        prepared.append(study_record)
    return prepared


def write_jsonl(records: list[dict[str, Any]], path: Path) -> None:
    """Write JSONL records for the agentic driver."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def build_subprocess_env(repo_root: Path, base_env: dict[str, str]) -> dict[str, str]:
    """Expose the in-repo recipe-lab package while preserving the caller's env."""
    env = dict(base_env)
    recipe_lab = str(repo_root / "tools" / "recipe-lab")
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        recipe_lab if not existing else recipe_lab + os.pathsep + existing
    )
    return env


def build_schedule(tasks: list[str], trials: int, seed: int) -> list[dict[str, Any]]:
    """Build schedule with one control and one treatment per (task, trial), independently shuffled.

    Args:
        tasks: List of task identifiers
        trials: Number of trials per task
        seed: Random seed for shuffling

    Returns:
        List of schedule entries, each with task, trial, arm
    """
    schedule: list[dict[str, Any]] = []
    rng = random.Random(seed)

    for task in tasks:
        for trial in range(1, trials + 1):
            pair = [
                {"task": task, "trial": trial, "arm": "control"},
                {"task": task, "trial": trial, "arm": "treatment"},
            ]
            rng.shuffle(pair)
            schedule.extend(pair)

    return schedule


def validate_budget(budget_usd: float) -> None:
    """Validate that budget is finite and positive.

    Raises:
        ValueError: If budget is not finite or not positive
    """
    if not math.isfinite(budget_usd):
        raise ValueError("Budget must be finite")
    if budget_usd <= 0:
        raise ValueError("Budget must be positive")


def invocation_budget(
    per_run_usd: float | None, max_total_usd: float, spent_usd: float
) -> str:
    """Return a finite Claude Code budget capped by the remaining study budget."""
    validate_budget(max_total_usd)
    if not math.isfinite(spent_usd) or spent_usd < 0:
        raise ValueError("Spent budget must be finite and non-negative")

    remaining = Decimal(str(max_total_usd)) - Decimal(str(spent_usd))
    if remaining <= 0:
        raise ValueError("Remaining budget must be positive")

    if per_run_usd is None:
        budget = remaining
    else:
        validate_budget(per_run_usd)
        budget = min(Decimal(str(per_run_usd)), remaining)
    return format(budget, "f")


def validate_api_key_env(api_key_env: str | None, environ: dict[str, str]) -> None:
    """Require a non-empty credential source before a paid study starts."""
    if not api_key_env:
        raise ValueError("--api-key-env is required for paid execution")
    if not environ.get(api_key_env):
        raise ValueError(f"credential environment variable {api_key_env!r} is unset")


def should_stop_before_next_task(spend: dict[str, Any], budget_usd: float) -> bool:
    """Check if runner should stop before next task.

    Stop if:
    - Any task has missing cost_usd (None)
    - Any task has zero request_count
    - Total spend >= budget

    Args:
        spend: Current spend record
        budget_usd: Budget cap

    Returns:
        True if should stop, False otherwise
    """
    total = spend.get("total_spent_usd", 0.0)
    if total >= budget_usd:
        return True

    for task_record in spend.get("tasks", []):
        cost = task_record.get("cost_usd")
        if cost is None:
            return True
        req_count = task_record.get("request_count", 0)
        if req_count == 0:
            return True

    return False


def validate_preflight(
    control_target: str,
    treatment_target: str,
    control_management_url: str,
    treatment_management_url: str,
    trials: int,
    task_ids: list[str],
) -> None:
    """Validate study parameters before execution.

    Args:
        control_target: Control arm target URL
        treatment_target: Treatment arm target URL
        control_management_url: Control arm management URL
        treatment_management_url: Treatment arm management URL
        trials: Number of trials per task
        task_ids: List of task instance IDs

    Raises:
        ValueError: If any parameter is invalid
    """
    # Validate all four endpoint URLs with proper parsing
    for name, url in [
        ("control target", control_target),
        ("treatment target", treatment_target),
        ("control management", control_management_url),
        ("treatment management", treatment_management_url),
    ]:
        if not url:
            raise ValueError(f"Invalid {name} URL: empty")
        try:
            parsed = urlparse(url)
            if not parsed.scheme or not parsed.netloc:
                raise ValueError(f"Invalid {name} URL: {url!r}")
            if parsed.scheme not in ("http", "https"):
                raise ValueError(f"Invalid {name} URL: {url!r}")
        except Exception as e:
            raise ValueError(f"Invalid {name} URL: {url!r}") from e

    # Validate trials
    if trials <= 0:
        raise ValueError("Trials must be positive")

    # Validate task IDs
    if not task_ids:
        raise ValueError("Task list cannot be empty")

    seen = set()
    for task_id in task_ids:
        # Check duplicates
        if task_id in seen:
            raise ValueError(f"Duplicate task ID: {task_id}")
        seen.add(task_id)

        # Check path safety
        if "/" in task_id or "\\" in task_id or ".." in task_id or " " in task_id:
            raise ValueError(f"Path-unsafe task ID: {task_id}")


def build_run_command(
    arm: str,
    tasks_file: Path,
    task_id: str,
    trial: int,
    out_dir: Path,
    claude_bin: str,
    target_url: str,
    management_url: str,
    parent_model: str,
    cheap_model: str,
    request_id_prefix: str | None = None,
    api_key_env: str | None = None,
    per_run_usd: str | None = None,
    disable_slash_commands: bool = False,
    system_prompt: str | None = None,
    tools: str | None = None,
    max_turns: int = 60,
    timeout_s: int = 1800,
    client_model: str | None = None,
) -> list[str]:
    """Build the recipe-lab run-agentic command for one task instance.

    Args:
        arm: "control" or "treatment"
        tasks_file: Path to tasks JSONL file
        task_id: Single task instance_id to execute
        trial: Trial number
        out_dir: Output directory for this arm/trial/task
        claude_bin: Path to claude binary
        target_url: Target endpoint URL
        management_url: Management endpoint URL (unused by run-agentic but needed for fetch)
        parent_model: Parent model used when no client entrypoint is set
        client_model: Router entrypoint used for normal and auxiliary calls
        cheap_model: Cheap model (unused, control/treatment differ in routing config)

    Returns:
        Command list with --only to restrict to task_id
    """
    entrypoint = client_model or parent_model
    cmd = [
        sys.executable,
        "-m",
        "recipe_lab.cli",
        "run-agentic",
        "--capture-transcripts",
        "--tasks",
        str(tasks_file),
        "--only",
        task_id,
        "--target",
        target_url,
        "--out",
        str(out_dir),
        "--claude-bin",
        claude_bin,
        "--model",
        entrypoint,
        "--small-fast-model",
        entrypoint,
        "--max-turns",
        str(max_turns),
        "--timeout-s",
        str(timeout_s),
        "--env",
        DEFAULT_CLIENT_ENV,
    ]
    if api_key_env:
        cmd.extend(["--api-key-env", api_key_env])
    if request_id_prefix:
        cmd.extend(["--request-id-prefix", request_id_prefix])
    if per_run_usd is not None:
        cmd.extend(["--max-budget-usd", per_run_usd])
    if disable_slash_commands:
        cmd.append("--disable-slash-commands")
    if system_prompt:
        cmd.extend(["--system-prompt", system_prompt])
    if tools:
        cmd.extend(["--tools", tools])
    return cmd


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read JSONL records from path."""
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


def collapse_journal_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Collapse duplicate journal rows by request_id, keeping final outcome."""
    by_request: dict[str, dict[str, Any]] = {}
    for row in rows:
        req_id = row.get("request_id")
        path = str(row.get("path") or "")
        if req_id and "/count_tokens" not in path:
            by_request[req_id] = row
    return by_request


def billable_replay_cost(replay: dict[str, Any]) -> float | None:
    """Return billed cost, treating a proven pre-upstream failure as zero."""
    raw_cost = replay.get("actual_cost", replay.get("cost_usd"))
    if raw_cost is not None:
        try:
            cost = float(raw_cost)
        except (ValueError, TypeError):
            return None
        return cost if math.isfinite(cost) and cost >= 0.0 else None

    usage_is_empty = all(
        replay.get(field) in (None, 0)
        for field in ("prompt_tokens", "completion_tokens", "total_tokens")
    )
    pre_upstream_failure = (
        replay.get("response_status") in (502, 503, 504)
        and replay.get("lifecycle_state") == "failed"
        and replay.get("terminal_reason") == "upstream_connect_failure"
        and usage_is_empty
    )
    return 0.0 if pre_upstream_failure else None


def fetch_and_filter_replay(
    management_url: str,
    journal_by_request: dict[str, dict[str, Any]],
    out_path: Path,
) -> None:
    """Fetch replay from management URL and filter by journal request IDs.

    Args:
        management_url: Management endpoint base URL
        journal_by_request: Final journal row for each request ID
        out_path: Output path for filtered replay JSONL
    """
    # Fetch all replays
    replays = router_replay.fetch_replays(management_url, show_details=True)

    # Request IDs are only run-scoped. Keep the session join too so an older
    # Router record cannot be mistaken for this run when an ID is reused.
    filtered = []
    for replay in replays:
        request_id = replay.get("request_id")
        journal = journal_by_request.get(request_id)
        if journal is None:
            continue
        expected_session = journal.get("session_header")
        replay_session = replay.get("session_id")
        if expected_session and replay_session != expected_session:
            continue
        filtered.append(replay)

    # Write filtered replay
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as handle:
        for record in filtered:
            handle.write(json.dumps(record) + "\n")


def compute_task_cost(run_dir: Path, management_url: str) -> tuple[float | None, int]:
    """Compute cost and request count for one task run.

    Args:
        run_dir: Task run directory (contains requests/)
        management_url: Management URL to fetch replay

    Returns:
        (cost_usd, request_count) or (None, 0) if incomplete
    """
    requests_dir = run_dir / "requests"
    if not requests_dir.is_dir():
        return (None, 0)

    # Find instance journal
    journal_files = list(requests_dir.glob("*.jsonl"))
    if not journal_files:
        return (None, 0)

    journal_path = journal_files[0]
    instance_id = journal_path.stem

    journal_rows = read_jsonl(journal_path)
    journal_by_req = collapse_journal_rows(journal_rows)

    if not journal_by_req:
        return (None, 0)
    request_count = len(journal_by_req)

    # Fetch and filter replay
    replays_dir = run_dir / "replays"
    replay_path = replays_dir / f"{instance_id}.jsonl"
    try:
        fetch_and_filter_replay(management_url, journal_by_req, replay_path)
    except router_replay.ReplayFetchError:
        return None, request_count

    replay_rows = read_jsonl(replay_path)
    replay_by_req = {}
    for replay in replay_rows:
        request_id = replay.get("request_id")
        journal = journal_by_req.get(request_id)
        if journal is None:
            continue
        expected_session = journal.get("session_header")
        if expected_session and replay.get("session_id") != expected_session:
            continue
        replay_by_req[request_id] = replay

    # Check completeness
    if set(journal_by_req.keys()) != set(replay_by_req.keys()):
        return (None, request_count)

    # Sum costs
    total_cost = 0.0
    for replay in replay_by_req.values():
        cost = billable_replay_cost(replay)
        if cost is None:
            return (None, request_count)
        total_cost += cost

    return (total_cost, request_count)


def run_study(
    tasks_file: Path,
    control_target: str,
    treatment_target: str,
    control_management_url: str,
    treatment_management_url: str,
    trials: int,
    seed: int,
    max_total_usd: float,
    out: Path,
    claude_bin: str,
    parent_model: str,
    cheap_model: str,
    api_key_env: str | None,
    per_run_usd: float | None,
    disable_slash_commands: bool,
    system_prompt: str | None,
    tools: str | None,
    max_turns: int,
    timeout_s: int,
    preflight_only: bool,
    client_model: str | None = None,
) -> int:
    """Run the paired subagent cost study.

    Args:
        tasks_file: Path to tasks JSONL
        control_target: Control arm target URL
        treatment_target: Treatment arm target URL
        control_management_url: Control management URL
        treatment_management_url: Treatment management URL
        trials: Number of trials per task
        seed: Random seed
        max_total_usd: Budget cap
        out: Output directory
        claude_bin: Path to claude binary
        parent_model: Parent model
        cheap_model: Cheap model
        client_model: Requested Router entrypoint, if distinct from the parent model
        api_key_env: Environment variable holding the client credential
        per_run_usd: Per-run Claude Code budget cap
        disable_slash_commands: Disable Claude Code skills and slash commands
        system_prompt: System prompt handed to Claude Code
        tools: Comma-separated Claude Code tools
        max_turns: Headless client turn budget per task
        timeout_s: Per-task wall-clock limit in seconds
        preflight_only: If True, validate and write plan without running

    Returns:
        Exit code
    """
    validate_budget(max_total_usd)
    if per_run_usd is not None:
        validate_budget(per_run_usd)
    system_prompt = DEFAULT_SYSTEM_PROMPT if system_prompt is None else system_prompt
    if not preflight_only:
        validate_api_key_env(api_key_env, dict(os.environ))

    # Read and validate tasks
    task_records = read_jsonl(tasks_file)
    if not task_records:
        print(f"No tasks found in {tasks_file}", file=sys.stderr)
        return 1

    # Validate all task records before extracting IDs
    task_ids = []
    for idx, record in enumerate(task_records):
        if not isinstance(record, dict):
            print(f"Task record {idx} is not an object", file=sys.stderr)
            return 1
        if "instance_id" not in record:
            print(f"Task record {idx} missing instance_id", file=sys.stderr)
            return 1
        instance_id = record["instance_id"]
        if not isinstance(instance_id, str):
            print(
                f"Task record {idx} instance_id is not a string: {type(instance_id).__name__}",
                file=sys.stderr,
            )
            return 1
        if not instance_id:
            print(f"Task record {idx} has empty instance_id", file=sys.stderr)
            return 1
        task_ids.append(instance_id)

    # Preflight validation
    validate_preflight(
        control_target=control_target,
        treatment_target=treatment_target,
        control_management_url=control_management_url,
        treatment_management_url=treatment_management_url,
        trials=trials,
        task_ids=task_ids,
    )

    # Build schedule
    schedule = build_schedule(task_ids, trials, seed)
    if per_run_usd is not None:
        projected = Decimal(str(per_run_usd)) * len(schedule)
        if projected > Decimal(str(max_total_usd)):
            raise ValueError(
                "per-run budget multiplied by scheduled runs exceeds the total budget"
            )

    # Compute file hash
    tasks_file_hash = hashlib.sha256(tasks_file.read_bytes()).hexdigest()[:16]
    study_task_records = with_delegation_requirement(task_records)
    out.mkdir(parents=True, exist_ok=True)
    study_tasks_file = out / "study-tasks.jsonl"
    write_jsonl(study_task_records, study_tasks_file)
    study_tasks_hash = hashlib.sha256(study_tasks_file.read_bytes()).hexdigest()[:16]

    # Compute privacy-safe config hashes (do not store raw URLs with credentials)
    control_hash = hashlib.sha256(control_target.encode()).hexdigest()[:16]
    treatment_hash = hashlib.sha256(treatment_target.encode()).hexdigest()[:16]

    # Write study plan with reproducible metadata
    plan = {
        "schema": SCHEMA,
        "tasks": task_ids,
        "task_count": len(task_ids),
        "trials": trials,
        "trial_count": trials,
        "seed": seed,
        "max_total_usd": max_total_usd,
        "tasks_file_sha256": tasks_file_hash,
        "study_tasks_file_sha256": study_tasks_hash,
        "delegation_requirement": GENERAL_PURPOSE_DELEGATION_PROMPT.strip(),
        "control_target_hash": control_hash,
        "treatment_target_hash": treatment_hash,
        "parent_model": parent_model,
        "client_model": client_model or parent_model,
        "cheap_model": cheap_model,
        "claude_bin": claude_bin,
        "run_controls": {
            "api_key_env": api_key_env,
            "per_run_usd": per_run_usd,
            "disable_slash_commands": disable_slash_commands,
            "system_prompt": system_prompt,
            "tools": tools,
            "max_turns": max_turns,
            "timeout_s": timeout_s,
        },
        "schedule": schedule,
    }

    plan_path = out / "study-plan.json"
    with plan_path.open("w", encoding="utf-8") as handle:
        json.dump(plan, handle, indent=2)

    if preflight_only:
        print(f"Preflight OK: plan written to {plan_path}")
        return 0

    # Initialize spend
    spend: dict[str, Any] = {
        "schema": SCHEMA,
        "total_spent_usd": 0.0,
        "tasks": [],
    }
    spend_path = out / "spend.json"

    # Run schedule
    completed_runs = 0
    for entry in schedule:
        # Check stop conditions
        if should_stop_before_next_task(spend, max_total_usd):
            print("Stopping: budget reached or incomplete cost data", file=sys.stderr)
            break

        task = entry["task"]
        trial = entry["trial"]
        arm = entry["arm"]

        # Determine target and management URLs
        if arm == "control":
            target_url = control_target
            mgmt_url = control_management_url
        else:
            target_url = treatment_target
            mgmt_url = treatment_management_url

        # Build output directory
        arm_dir = out / "runs" / arm / f"trial-{trial:02d}" / task
        arm_dir.mkdir(parents=True, exist_ok=True)
        run_budget = invocation_budget(
            per_run_usd,
            max_total_usd=max_total_usd,
            spent_usd=float(spend["total_spent_usd"]),
        )

        # Run task
        cmd = build_run_command(
            arm=arm,
            tasks_file=study_tasks_file,
            task_id=task,
            trial=trial,
            out_dir=arm_dir,
            claude_bin=claude_bin,
            target_url=target_url,
            management_url=mgmt_url,
            parent_model=parent_model,
            cheap_model=cheap_model,
            request_id_prefix=f"study-{arm}-t{trial:02d}-",
            api_key_env=api_key_env,
            per_run_usd=run_budget,
            disable_slash_commands=disable_slash_commands,
            system_prompt=system_prompt,
            tools=tools,
            max_turns=max_turns,
            timeout_s=timeout_s,
            client_model=client_model,
        )

        print(f"Running {arm} trial {trial} task {task}...", file=sys.stderr)
        result = subprocess.run(
            cmd,
            check=False,
            env=build_subprocess_env(Path(__file__).resolve().parents[2], os.environ),
        )
        if result.returncode != 0:
            print(f"Task {task} arm {arm} trial {trial} failed", file=sys.stderr)

        # Compute cost
        cost_usd, req_count = compute_task_cost(arm_dir, mgmt_url)

        # Update spend
        task_spend = {
            "task": task,
            "trial": trial,
            "arm": arm,
            "cost_usd": cost_usd,
            "request_count": req_count,
        }
        spend["tasks"].append(task_spend)

        if cost_usd is not None:
            spend["total_spent_usd"] += cost_usd

        # Write spend
        with spend_path.open("w", encoding="utf-8") as handle:
            json.dump(spend, handle, indent=2)

        if result.returncode != 0:
            return 1
        if cost_usd is None or req_count <= 0:
            print(
                "Stopping: incomplete cost data for the completed invocation",
                file=sys.stderr,
            )
            return 1
        completed_runs += 1

    return 0 if completed_runs == len(schedule) else 1


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description="Run paired subagent cost study")
    parser.add_argument("--tasks", required=True, help="Tasks JSONL file")
    parser.add_argument("--control-target", required=True, help="Control target URL")
    parser.add_argument(
        "--treatment-target", required=True, help="Treatment target URL"
    )
    parser.add_argument(
        "--control-management-url", required=True, help="Control management URL"
    )
    parser.add_argument(
        "--treatment-management-url", required=True, help="Treatment management URL"
    )
    parser.add_argument("--trials", type=int, required=True, help="Trials per task")
    parser.add_argument("--seed", type=int, required=True, help="Random seed")
    parser.add_argument(
        "--max-total-usd", type=float, required=True, help="Budget cap in USD"
    )
    parser.add_argument("--out", required=True, help="Output directory")
    parser.add_argument("--claude-bin", default="claude", help="Claude binary path")
    parser.add_argument("--parent-model", required=True, help="Parent model")
    parser.add_argument(
        "--client-model",
        help="Model requested by the client, such as the Router entrypoint",
    )
    parser.add_argument("--cheap-model", required=True, help="Cheap model")
    parser.add_argument(
        "--api-key-env",
        default=None,
        help="Environment variable holding the client credential",
    )
    parser.add_argument(
        "--per-run-usd",
        type=float,
        default=None,
        help="Per-run Claude Code budget cap in USD",
    )
    parser.add_argument(
        "--disable-slash-commands",
        action="store_true",
        help="Disable Claude Code skills and slash commands",
    )
    parser.add_argument(
        "--system-prompt",
        default=DEFAULT_SYSTEM_PROMPT,
        help="Claude Code system prompt",
    )
    parser.add_argument(
        "--tools", default=None, help="Comma-separated Claude Code tools"
    )
    parser.add_argument("--max-turns", type=int, default=60, help="Turns per task")
    parser.add_argument(
        "--timeout-s", type=int, default=1800, help="Wall-clock limit per task"
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="Validate config and write plan without running",
    )

    args = parser.parse_args(argv)

    return run_study(
        tasks_file=Path(args.tasks),
        control_target=args.control_target,
        treatment_target=args.treatment_target,
        control_management_url=args.control_management_url,
        treatment_management_url=args.treatment_management_url,
        trials=args.trials,
        seed=args.seed,
        max_total_usd=args.max_total_usd,
        out=Path(args.out),
        claude_bin=args.claude_bin,
        parent_model=args.parent_model,
        cheap_model=args.cheap_model,
        api_key_env=args.api_key_env,
        per_run_usd=args.per_run_usd,
        disable_slash_commands=args.disable_slash_commands,
        system_prompt=args.system_prompt,
        tools=args.tools,
        max_turns=args.max_turns,
        timeout_s=args.timeout_s,
        preflight_only=args.preflight_only,
        client_model=args.client_model,
    )


if __name__ == "__main__":
    sys.exit(main())
