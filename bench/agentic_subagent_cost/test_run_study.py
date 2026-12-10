"""Tests for the study runner."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from pathlib import Path
from typing import Any

import pytest

from bench.agentic_subagent_cost.run_study import (
    build_run_command,
    build_schedule,
    validate_preflight,
)


def test_schedule_contains_exactly_one_control_and_one_treatment_per_task_trial():
    """Each (task, trial) pair gets exactly one control and one treatment."""
    tasks = ["task-a", "task-b", "task-c"]
    trials = 3
    seed = 42

    schedule = build_schedule(tasks, trials, seed)

    # Check total count
    assert len(schedule) == len(tasks) * trials * 2

    # Group by (task, trial)
    by_task_trial: dict[tuple[str, int], list[dict[str, str]]] = {}
    for entry in schedule:
        key = (entry["task"], entry["trial"])
        by_task_trial.setdefault(key, []).append(entry)

    # Every (task, trial) has exactly 2 entries: one control, one treatment
    assert len(by_task_trial) == len(tasks) * trials
    for key, entries in by_task_trial.items():
        assert len(entries) == 2, f"{key} has {len(entries)} entries"
        arms = {e["arm"] for e in entries}
        assert arms == {"control", "treatment"}, f"{key} has arms {arms}"


def test_schedule_stable_for_same_seed():
    """Same tasks, trials, seed produces identical schedule."""
    tasks = ["task-x", "task-y"]
    trials = 2
    seed = 123

    schedule_1 = build_schedule(tasks, trials, seed)
    schedule_2 = build_schedule(tasks, trials, seed)

    assert schedule_1 == schedule_2


def test_schedule_shuffles_each_pair_independently():
    """Each (task, trial) pair is shuffled with the requested seed."""
    tasks = ["task-a", "task-b"]
    trials = 10
    seed = 999

    schedule = build_schedule(tasks, trials, seed)

    # Collect the order for each (task, trial)
    by_task_trial: dict[tuple[str, int], list[str]] = {}
    for entry in schedule:
        key = (entry["task"], entry["trial"])
        by_task_trial.setdefault(key, []).append(entry["arm"])

    # Check that not all pairs have the same order (proves independence)
    orders = [tuple(arms) for arms in by_task_trial.values()]
    unique_orders = set(orders)
    # With 20 pairs and random shuffle, we expect at least 2 different orders
    assert len(unique_orders) >= 2, f"All pairs have identical order: {unique_orders}"

    # Verify determinism: rebuild and check order matches
    schedule_2 = build_schedule(tasks, trials, seed)
    by_task_trial_2: dict[tuple[str, int], list[str]] = {}
    for entry in schedule_2:
        key = (entry["task"], entry["trial"])
        by_task_trial_2.setdefault(key, []).append(entry["arm"])

    assert by_task_trial == by_task_trial_2


def test_runner_refuses_to_start_without_positive_budget(tmp_path: Path):
    """Runner must reject zero or negative budget."""
    from bench.agentic_subagent_cost.run_study import validate_budget

    with pytest.raises(ValueError, match="Budget must be positive"):
        validate_budget(0.0)

    with pytest.raises(ValueError, match="Budget must be positive"):
        validate_budget(-1.0)

    # Positive is OK
    validate_budget(0.01)
    validate_budget(10.0)


def test_runner_rejects_non_finite_budgets() -> None:
    """NaN and infinity cannot provide a spend bound."""
    from bench.agentic_subagent_cost.run_study import validate_budget

    with pytest.raises(ValueError, match="finite"):
        validate_budget(float("nan"))

    with pytest.raises(ValueError, match="finite"):
        validate_budget(float("inf"))


def test_invocation_budget_uses_remaining_total_when_no_run_cap_is_set() -> None:
    """Every paid invocation needs a finite client-side cap."""
    from bench.agentic_subagent_cost.run_study import invocation_budget

    assert invocation_budget(None, max_total_usd=10.0, spent_usd=3.25) == "6.75"
    assert invocation_budget(2.0, max_total_usd=10.0, spent_usd=3.25) == "2.0"
    assert invocation_budget(8.0, max_total_usd=10.0, spent_usd=3.25) == "6.75"


def test_delegation_prompt_allows_parent_repair() -> None:
    """The study must be able to observe parent rework of a child result."""
    from bench.agentic_subagent_cost.run_study import with_delegation_requirement

    prepared = with_delegation_requirement(
        [{"instance_id": "task-1", "problem_statement": "fix"}]
    )
    prompt = prepared[0]["problem_statement"]

    assert "inspect and test the result" in prompt
    assert "repair" in prompt
    assert "do not modify repository files" not in prompt.lower()


def test_runner_stops_before_next_call_when_cost_is_missing(tmp_path: Path):
    """Runner stops before the next task if cost/request data is incomplete."""
    from bench.agentic_subagent_cost.run_study import should_stop_before_next_task

    # Missing cost in spend record
    spend = {
        "schema": "recipe-lab-agentic-subagent-cost-v1",
        "total_spent_usd": 1.0,
        "tasks": [{"task": "task-a", "trial": 1, "arm": "control", "cost_usd": None}],
    }
    result = should_stop_before_next_task(spend, budget_usd=10.0)
    assert result is True, "Should stop when cost_usd is None"

    # Missing request count
    spend_no_req = {
        "schema": "recipe-lab-agentic-subagent-cost-v1",
        "total_spent_usd": 1.0,
        "tasks": [
            {
                "task": "task-b",
                "trial": 1,
                "arm": "treatment",
                "cost_usd": 0.5,
                "request_count": 0,
            }
        ],
    }
    result_no_req = should_stop_before_next_task(spend_no_req, budget_usd=10.0)
    assert result_no_req is True, "Should stop when request_count is zero"

    # Complete
    spend_ok = {
        "schema": "recipe-lab-agentic-subagent_cost-v1",
        "total_spent_usd": 1.0,
        "tasks": [
            {
                "task": "task-c",
                "trial": 1,
                "arm": "control",
                "cost_usd": 1.0,
                "request_count": 5,
            }
        ],
    }
    result_ok = should_stop_before_next_task(spend_ok, budget_usd=10.0)
    assert result_ok is False, "Should not stop when complete"


def test_runner_stops_when_known_spend_reaches_cap(tmp_path: Path):
    """Runner stops before next task when total_spent_usd >= budget."""
    from bench.agentic_subagent_cost.run_study import should_stop_before_next_task

    spend = {
        "schema": "recipe-lab-agentic-subagent-cost-v1",
        "total_spent_usd": 10.0,
        "tasks": [
            {
                "task": "task-x",
                "trial": 1,
                "arm": "control",
                "cost_usd": 10.0,
                "request_count": 1,
            }
        ],
    }

    # Budget exactly met
    assert should_stop_before_next_task(spend, budget_usd=10.0) is True

    # Budget exceeded
    assert should_stop_before_next_task(spend, budget_usd=9.0) is True

    # Budget not met
    assert should_stop_before_next_task(spend, budget_usd=11.0) is False


def test_compute_task_cost_reads_actual_cost_from_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Router Replay stores the billed amount as ``actual_cost``."""
    from recipe_lab.adapters import router_replay

    from bench.agentic_subagent_cost.run_study import compute_task_cost

    run_dir = tmp_path / "trial-01" / "task-1"
    requests = run_dir / "requests"
    requests.mkdir(parents=True)
    (requests / "task-1.jsonl").write_text(
        json.dumps({"request_id": "req-1", "response_status": 200}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        router_replay,
        "fetch_replays",
        lambda *_args, **_kwargs: [
            {"request_id": "req-1", "actual_cost": 0.0125},
            {"request_id": "not-this-task", "actual_cost": 9.0},
        ],
    )

    assert compute_task_cost(run_dir, "http://router:8080") == (0.0125, 1)


def test_compute_task_cost_ignores_replay_rows_from_an_older_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A reused request-id must not mix cost from an earlier Router session."""
    from recipe_lab.adapters import router_replay

    from bench.agentic_subagent_cost.run_study import compute_task_cost

    run_dir = tmp_path / "trial-01" / "task-1"
    requests = run_dir / "requests"
    requests.mkdir(parents=True)
    (requests / "task-1.jsonl").write_text(
        json.dumps(
            {
                "request_id": "req-1",
                "session_header": "current-session",
                "response_status": 200,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        router_replay,
        "fetch_replays",
        lambda *_args, **_kwargs: [
            {
                "request_id": "req-1",
                "session_id": "current-session",
                "actual_cost": 0.0125,
            },
            {
                "request_id": "req-1",
                "session_id": "older-session",
                "response_status": 503,
            },
        ],
    )

    assert compute_task_cost(run_dir, "http://router:8080") == (0.0125, 1)


def test_compute_task_cost_ignores_count_tokens_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Token-counting calls are not billed model requests or Replay rows."""
    from recipe_lab.adapters import router_replay

    from bench.agentic_subagent_cost.run_study import compute_task_cost

    run_dir = tmp_path / "trial-01" / "task-1"
    requests = run_dir / "requests"
    requests.mkdir(parents=True)
    (requests / "task-1.jsonl").write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {
                    "request_id": "req-1",
                    "path": "/v1/messages",
                    "response_status": 200,
                },
                {
                    "request_id": "req-count",
                    "path": "/v1/messages/count_tokens",
                    "request_class": "auxiliary",
                    "response_status": 200,
                },
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        router_replay,
        "fetch_replays",
        lambda *_args, **_kwargs: [
            {"request_id": "req-1", "actual_cost": 0.0125},
        ],
    )

    assert compute_task_cost(run_dir, "http://router:8080") == (0.0125, 1)


def test_compute_task_cost_keeps_attempt_count_when_replay_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A rejected request without Replay is visible as an incomplete attempt."""
    from recipe_lab.adapters import router_replay

    from bench.agentic_subagent_cost.run_study import compute_task_cost

    run_dir = tmp_path / "trial-01" / "task-1"
    requests = run_dir / "requests"
    requests.mkdir(parents=True)
    (requests / "task-1.jsonl").write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"request_id": "req-1", "response_status": 200},
                {"request_id": "req-2", "response_status": 400},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        router_replay,
        "fetch_replays",
        lambda *_args, **_kwargs: [
            {"request_id": "req-1", "actual_cost": 0.0125},
        ],
    )

    assert compute_task_cost(run_dir, "http://router:8080") == (None, 2)


def test_compute_task_cost_counts_pre_upstream_connection_failure_as_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A failed upstream connect has no model usage and therefore no billable cost."""
    from recipe_lab.adapters import router_replay

    from bench.agentic_subagent_cost.run_study import compute_task_cost

    run_dir = tmp_path / "trial-01" / "task-1"
    requests = run_dir / "requests"
    requests.mkdir(parents=True)
    (requests / "task-1.jsonl").write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"request_id": "req-ok", "response_status": 200},
                {"request_id": "req-connect-failed", "response_status": 503},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        router_replay,
        "fetch_replays",
        lambda *_args, **_kwargs: [
            {"request_id": "req-ok", "actual_cost": 0.0125},
            {
                "request_id": "req-connect-failed",
                "response_status": 503,
                "lifecycle_state": "failed",
                "terminal_reason": "upstream_connect_failure",
            },
        ],
    )

    assert compute_task_cost(run_dir, "http://router:8080") == (0.0125, 2)


def test_compute_task_cost_rejects_unexplained_missing_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Missing cost without evidence that upstream was never contacted is incomplete."""
    from recipe_lab.adapters import router_replay

    from bench.agentic_subagent_cost.run_study import compute_task_cost

    run_dir = tmp_path / "trial-01" / "task-1"
    requests = run_dir / "requests"
    requests.mkdir(parents=True)
    (requests / "task-1.jsonl").write_text(
        json.dumps({"request_id": "req-unknown", "response_status": 200}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        router_replay,
        "fetch_replays",
        lambda *_args, **_kwargs: [
            {"request_id": "req-unknown", "response_status": 200},
        ],
    )

    assert compute_task_cost(run_dir, "http://router:8080") == (None, 1)


def test_runner_passes_parent_as_small_fast_model_in_both_arms():
    """Runner must pass parent_model as --small-fast-model to both arms."""
    from bench.agentic_subagent_cost.run_study import build_run_command

    parent_model = "claude-sonnet-4-20250514"
    cheap_model = "claude-haiku-4-20250514"

    # Control arm
    cmd_control = build_run_command(
        arm="control",
        tasks_file=Path("/tmp/tasks.jsonl"),
        task_id="task-1",
        trial=1,
        out_dir=Path("/tmp/out"),
        claude_bin="claude",
        target_url="http://control:3000",
        management_url="http://control:8080",
        parent_model=parent_model,
        cheap_model=cheap_model,
    )
    assert "--small-fast-model" in cmd_control
    idx = cmd_control.index("--small-fast-model")
    assert cmd_control[idx + 1] == parent_model

    # Treatment arm
    cmd_treatment = build_run_command(
        arm="treatment",
        tasks_file=Path("/tmp/tasks.jsonl"),
        task_id="task-1",
        trial=1,
        out_dir=Path("/tmp/out"),
        claude_bin="claude",
        target_url="http://treatment:3000",
        management_url="http://treatment:8080",
        parent_model=parent_model,
        cheap_model=cheap_model,
    )
    assert "--small-fast-model" in cmd_treatment
    idx_t = cmd_treatment.index("--small-fast-model")
    assert cmd_treatment[idx_t + 1] == parent_model


def test_study_tasks_require_one_general_purpose_builder_and_preserve_issue():
    """The formal prompt must force one builder while leaving the issue unchanged."""
    from bench.agentic_subagent_cost.run_study import (
        GENERAL_PURPOSE_DELEGATION_PROMPT,
        with_delegation_requirement,
    )

    issue = "Original issue body.\n\nKeep this text byte-for-byte."
    records = [{"instance_id": "task-1", "problem_statement": issue}]

    study_records = with_delegation_requirement(records)

    assert records[0]["problem_statement"] == issue
    prompt = study_records[0]["problem_statement"]
    assert prompt.startswith(GENERAL_PURPOSE_DELEGATION_PROMPT)
    assert prompt.endswith(issue)
    assert prompt == GENERAL_PURPOSE_DELEGATION_PROMPT + issue


def test_delegation_requirement_covers_every_repository_file_edit():
    """The parent must delegate docs and tests too, not only files called source."""
    from bench.agentic_subagent_cost.run_study import (
        GENERAL_PURPOSE_DELEGATION_PROMPT,
    )

    assert "repository file edit" in GENERAL_PURPOSE_DELEGATION_PROMPT
    assert "source edit" not in GENERAL_PURPOSE_DELEGATION_PROMPT


def test_study_tasks_reject_records_without_an_issue_body():
    """A task without a problem statement cannot satisfy the fixed protocol."""
    from bench.agentic_subagent_cost.run_study import with_delegation_requirement

    with pytest.raises(ValueError, match="problem_statement"):
        with_delegation_requirement(
            [{"instance_id": "task-1", "problem_statement": ""}]
        )


def test_runner_uses_current_interpreter_and_pins_the_parent_entry_model():
    """The driver must run with the active Python and request the parent entry model."""
    from bench.agentic_subagent_cost.run_study import build_run_command

    parent_model = "claude-sonnet-5-5"

    cmd = build_run_command(
        arm="control",
        tasks_file=Path("/tmp/tasks.jsonl"),
        task_id="task-1",
        trial=1,
        out_dir=Path("/tmp/out"),
        claude_bin="claude",
        target_url="http://control:3000",
        management_url="http://control:8080",
        parent_model=parent_model,
        cheap_model="claude-haiku-5-5",
    )

    assert cmd[:3] == [sys.executable, "-m", "recipe_lab.cli"]
    model_idx = cmd.index("--model")
    assert cmd[model_idx + 1] == parent_model


def test_runner_forwards_credentials_budget_and_execution_controls():
    """Every paid-run and isolation control must reach the recipe-lab CLI."""
    from bench.agentic_subagent_cost.run_study import build_run_command

    cmd = build_run_command(
        arm="treatment",
        tasks_file=Path("/tmp/tasks.jsonl"),
        task_id="task-1",
        trial=2,
        out_dir=Path("/tmp/out"),
        claude_bin="/opt/claude",
        target_url="http://treatment:3000",
        management_url="http://treatment:8080",
        parent_model="claude-sonnet-5-5",
        cheap_model="claude-haiku-5-5",
        api_key_env="UNEX_API_KEY",
        per_run_usd="0.35",
        disable_slash_commands=True,
        system_prompt="delegate the edit",
        tools="Task,Read,Edit,Write,Bash",
        max_turns=40,
        timeout_s=900,
    )

    expected_pairs = {
        "--api-key-env": "UNEX_API_KEY",
        "--max-budget-usd": "0.35",
        "--system-prompt": "delegate the edit",
        "--tools": "Task,Read,Edit,Write,Bash",
        "--max-turns": "40",
        "--timeout-s": "900",
    }
    for flag, value in expected_pairs.items():
        index = cmd.index(flag)
        assert cmd[index + 1] == value
    assert "--disable-slash-commands" in cmd
    assert "ANTHROPIC_API_KEY" not in cmd


def test_runner_forwards_request_id_prefix():
    """Every paired run needs a unique Router request-id namespace."""
    from bench.agentic_subagent_cost.run_study import build_run_command

    cmd = build_run_command(
        arm="treatment",
        tasks_file=Path("/tmp/tasks.jsonl"),
        task_id="task-1",
        trial=2,
        out_dir=Path("/tmp/out"),
        claude_bin="claude",
        target_url="http://treatment:3000",
        management_url="http://treatment:8080",
        parent_model="claude-sonnet-5-5",
        cheap_model="claude-haiku-5-5",
        request_id_prefix="study-treatment-t02-",
    )

    index = cmd.index("--request-id-prefix")
    assert cmd[index + 1] == "study-treatment-t02-"


def test_runner_command_uses_the_calibration_thinking_mode():
    """Both arms must use the client mode already exercised by calibration."""
    from bench.agentic_subagent_cost.run_study import build_run_command

    cmd = build_run_command(
        arm="control",
        tasks_file=Path("/tmp/tasks.jsonl"),
        task_id="task-1",
        trial=1,
        out_dir=Path("/tmp/out"),
        claude_bin="claude",
        target_url="http://control:3000",
        management_url="http://control:8080",
        parent_model="vllm-sr/auto",
        cheap_model="claude-haiku-5-5",
    )

    env_index = cmd.index("--env")
    assert cmd[env_index + 1] == "CLAUDE_CODE_DISABLE_THINKING=1"


def test_runner_environment_can_import_recipe_lab_without_inlining_the_key():
    """The child process needs the repo package path, not the credential value."""
    from bench.agentic_subagent_cost.run_study import build_subprocess_env

    env = build_subprocess_env(
        Path("/repo"),
        {"PATH": "/bin", "PYTHONPATH": "/existing", "UNEX_API_KEY": "secret"},
    )

    assert env["PYTHONPATH"] == "/repo/tools/recipe-lab:/existing"
    assert env["UNEX_API_KEY"] == "secret"
    assert "ANTHROPIC_API_KEY" not in env


def test_preflight_only_performs_no_model_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """--preflight-only validates config and writes plan without model calls."""
    from bench.agentic_subagent_cost.run_study import main

    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text('{"instance_id": "task-1", "problem_statement": "fix"}\n')

    out = tmp_path / "out"
    out.mkdir()

    # Mock subprocess to detect any calls
    call_log: list[Any] = []

    def mock_run(*args: Any, **kwargs: Any) -> Any:
        call_log.append((args, kwargs))
        raise RuntimeError("No subprocess calls allowed in preflight")

    monkeypatch.setattr("subprocess.run", mock_run)

    args = [
        "--tasks",
        str(tasks_file),
        "--control-target",
        "http://control:3000",
        "--treatment-target",
        "http://treatment:3000",
        "--control-management-url",
        "http://control:8080",
        "--treatment-management-url",
        "http://treatment:8080",
        "--trials",
        "1",
        "--seed",
        "42",
        "--max-total-usd",
        "5.0",
        "--out",
        str(out),
        "--claude-bin",
        "claude",
        "--parent-model",
        "claude-sonnet-4",
        "--cheap-model",
        "claude-haiku-4",
        "--preflight-only",
    ]

    result = main(args)
    assert result == 0

    # Check that study-plan.json was written
    plan_path = out / "study-plan.json"
    assert plan_path.is_file()

    # Verify no subprocess calls
    assert len(call_log) == 0, f"Preflight made subprocess calls: {call_log}"


def test_preflight_plan_records_paid_run_controls(tmp_path: Path):
    """The reproducible plan must include the controls that bound every paid run."""
    from bench.agentic_subagent_cost.run_study import main

    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text('{"instance_id": "task-1", "problem_statement": "fix"}\n')
    out = tmp_path / "out"

    result = main(
        [
            "--tasks",
            str(tasks_file),
            "--control-target",
            "http://control:3000",
            "--treatment-target",
            "http://treatment:3000",
            "--control-management-url",
            "http://control:8080",
            "--treatment-management-url",
            "http://treatment:8080",
            "--trials",
            "1",
            "--seed",
            "42",
            "--max-total-usd",
            "4.20",
            "--per-run-usd",
            "0.35",
            "--out",
            str(out),
            "--claude-bin",
            "claude",
            "--parent-model",
            "claude-sonnet-5-5",
            "--cheap-model",
            "claude-haiku-5-5",
            "--api-key-env",
            "UNEX_API_KEY",
            "--disable-slash-commands",
            "--system-prompt",
            "delegate the edit",
            "--tools",
            "Task,Read,Edit,Write,Bash",
            "--max-turns",
            "40",
            "--timeout-s",
            "900",
            "--preflight-only",
        ]
    )

    assert result == 0
    plan = json.loads((out / "study-plan.json").read_text(encoding="utf-8"))
    assert plan["run_controls"] == {
        "api_key_env": "UNEX_API_KEY",
        "per_run_usd": 0.35,
        "disable_slash_commands": True,
        "system_prompt": "delegate the edit",
        "tools": "Task,Read,Edit,Write,Bash",
        "max_turns": 40,
        "timeout_s": 900,
    }


def test_preflight_reuses_the_calibration_system_prompt_by_default(tmp_path: Path):
    """The formal runner must start from the delegation prompt proven above."""
    from bench.agentic_subagent_cost.run_study import DEFAULT_SYSTEM_PROMPT, main

    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text('{"instance_id": "task-1", "problem_statement": "fix"}\n')
    out = tmp_path / "out"

    result = main(
        [
            "--tasks",
            str(tasks_file),
            "--control-target",
            "http://control:3000",
            "--treatment-target",
            "http://treatment:3000",
            "--control-management-url",
            "http://control:8080",
            "--treatment-management-url",
            "http://treatment:8080",
            "--trials",
            "1",
            "--seed",
            "42",
            "--max-total-usd",
            "4.20",
            "--out",
            str(out),
            "--parent-model",
            "vllm-sr/auto",
            "--cheap-model",
            "claude-haiku-5-5",
            "--preflight-only",
        ]
    )

    assert result == 0
    plan = json.loads((out / "study-plan.json").read_text(encoding="utf-8"))
    assert plan["run_controls"]["system_prompt"] == DEFAULT_SYSTEM_PROMPT


def test_paid_execution_rejects_a_missing_api_key_before_any_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A provider credential must be present before the first paid subprocess."""
    import subprocess

    from bench.agentic_subagent_cost.run_study import run_study

    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text('{"instance_id": "task-1", "problem_statement": "fix"}\n')
    monkeypatch.delenv("UNEX_API_KEY", raising=False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("paid execution started"),
    )

    with pytest.raises(ValueError, match="UNEX_API_KEY"):
        run_study(
            tasks_file=tasks_file,
            control_target="http://control:3000",
            treatment_target="http://treatment:3000",
            control_management_url="http://control:8080",
            treatment_management_url="http://treatment:8080",
            trials=1,
            seed=42,
            max_total_usd=6.0,
            out=tmp_path / "out",
            claude_bin="claude",
            parent_model="vllm-sr/auto",
            cheap_model="claude-haiku-5-5",
            api_key_env="UNEX_API_KEY",
            per_run_usd=3.0,
            disable_slash_commands=True,
            system_prompt=None,
            tools="Task,Read,Edit,Write,Bash",
            max_turns=60,
            timeout_s=1800,
            preflight_only=False,
        )


def test_preflight_rejects_per_run_caps_that_can_exceed_the_total_budget(
    tmp_path: Path,
):
    """A full schedule must fit under the approved total cap before any run starts."""
    from bench.agentic_subagent_cost.run_study import main

    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text(
        '{"instance_id": "task-1", "problem_statement": "fix"}\n'
        '{"instance_id": "task-2", "problem_statement": "fix"}\n'
        '{"instance_id": "task-3", "problem_statement": "fix"}\n'
    )

    with pytest.raises(ValueError, match="per-run budget.*total"):
        main(
            [
                "--tasks",
                str(tasks_file),
                "--control-target",
                "http://control:3000",
                "--treatment-target",
                "http://treatment:3000",
                "--control-management-url",
                "http://control:8080",
                "--treatment-management-url",
                "http://treatment:8080",
                "--trials",
                "1",
                "--seed",
                "42",
                "--max-total-usd",
                "5.0",
                "--per-run-usd",
                "1.0",
                "--out",
                str(tmp_path / "out"),
                "--parent-model",
                "claude-sonnet-5-5",
                "--cheap-model",
                "claude-haiku-5-5",
                "--preflight-only",
            ]
        )


def test_failed_runner_leg_returns_nonzero_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A failed client invocation must not be logged as a successful study."""
    from bench.agentic_subagent_cost.run_study import run_study

    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text(
        '{"instance_id": "task-1", "problem_statement": "fix"}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_API_KEY", "present")
    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr(
        "bench.agentic_subagent_cost.run_study.compute_task_cost",
        lambda run_dir, management_url: (0.01, 1),
    )

    result = run_study(
        tasks_file=tasks_file,
        control_target="http://control:3000",
        treatment_target="http://treatment:3000",
        control_management_url="http://control:8080",
        treatment_management_url="http://treatment:8080",
        trials=1,
        seed=42,
        max_total_usd=5.0,
        out=tmp_path / "out",
        claude_bin="claude",
        parent_model="claude-sonnet-5-5",
        cheap_model="claude-haiku-5-5",
        api_key_env="TEST_API_KEY",
        per_run_usd=1.0,
        disable_slash_commands=True,
        system_prompt=None,
        tools="Task,Read,Edit,Write,Bash",
        max_turns=60,
        timeout_s=1800,
        preflight_only=False,
    )

    assert result == 1
    assert len(calls) == 1
    spend = json.loads((tmp_path / "out" / "spend.json").read_text())
    assert spend["tasks"][0]["cost_usd"] == pytest.approx(0.01)


def test_build_run_command_restricts_to_single_task_id():
    """build_run_command must generate --only <task_id> to restrict execution."""
    task_id = "task-123"
    tasks_file = Path("/fake/tasks.jsonl")

    cmd = build_run_command(
        arm="control",
        tasks_file=tasks_file,
        task_id=task_id,
        trial=1,
        out_dir=Path("/fake/out"),
        claude_bin="/usr/bin/claude",
        target_url="https://target.example",
        management_url="https://mgmt.example",
        parent_model="claude-3-5-sonnet-20241022",
        cheap_model="claude-3-5-haiku-20241022",
    )

    # Must contain --only with the task_id
    assert "--only" in cmd
    only_idx = cmd.index("--only")
    assert cmd[only_idx + 1] == task_id

    # Must contain --tasks with the file path
    assert "--tasks" in cmd
    tasks_idx = cmd.index("--tasks")
    assert cmd[tasks_idx + 1] == str(tasks_file)


def test_preflight_rejects_malformed_urls():
    """Preflight must reject obviously malformed endpoint URLs."""
    # Valid case
    validate_preflight(
        control_target="https://control.example",
        treatment_target="https://treatment.example",
        control_management_url="https://control-mgmt.example",
        treatment_management_url="https://treatment-mgmt.example",
        trials=5,
        task_ids=["task-1", "task-2"],
    )

    # Invalid URLs
    with pytest.raises(ValueError, match="[Ii]nvalid.*URL"):
        validate_preflight(
            control_target="not-a-url",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1"],
        )

    with pytest.raises(ValueError, match="[Ii]nvalid.*URL"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1"],
        )


def test_preflight_rejects_nonpositive_trials():
    """Preflight must reject trials <= 0."""
    with pytest.raises(ValueError, match="[Tt]rials.*positive"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=0,
            task_ids=["task-1"],
        )

    with pytest.raises(ValueError, match="[Tt]rials.*positive"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=-1,
            task_ids=["task-1"],
        )


def test_preflight_rejects_missing_or_duplicate_task_ids():
    """Preflight must reject missing or duplicate instance_ids."""
    # Empty tasks
    with pytest.raises(ValueError, match="[Tt]ask"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=[],
        )

    # Duplicates
    with pytest.raises(ValueError, match="[Dd]uplicate"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1", "task-2", "task-1"],
        )


def test_preflight_rejects_path_unsafe_task_ids():
    """Preflight must reject task_ids with path-unsafe characters."""
    with pytest.raises(ValueError, match="[Pp]ath.*unsafe"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1", "task/../evil"],
        )

    with pytest.raises(ValueError, match="[Pp]ath.*unsafe"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1", "task with spaces"],
        )


def test_preflight_validates_all_four_endpoint_urls():
    """Preflight must validate both target and management URLs with URL parsing."""
    # Valid case - all four URLs
    validate_preflight(
        control_target="https://control.example",
        treatment_target="https://treatment.example",
        control_management_url="https://control-mgmt.example",
        treatment_management_url="https://treatment-mgmt.example",
        trials=5,
        task_ids=["task-1"],
    )

    # Invalid control_management_url
    with pytest.raises(ValueError, match="[Ii]nvalid.*management.*URL"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="not-a-url",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1"],
        )

    # Invalid treatment_management_url
    with pytest.raises(ValueError, match="[Ii]nvalid.*management.*URL"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="https://treatment.example",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="http://",
            trials=5,
            task_ids=["task-1"],
        )

    # Empty URL should fail
    with pytest.raises(ValueError, match="[Ii]nvalid.*URL"):
        validate_preflight(
            control_target="https://control.example",
            treatment_target="",
            control_management_url="https://control-mgmt.example",
            treatment_management_url="https://treatment-mgmt.example",
            trials=5,
            task_ids=["task-1"],
        )


def test_preflight_rejects_malformed_task_records(tmp_path: Path):
    """Preflight must fail if any task record is missing or has invalid instance_id."""
    from bench.agentic_subagent_cost.run_study import main

    # Create tasks file with mixed valid/malformed records
    tasks_file = tmp_path / "tasks.jsonl"
    with tasks_file.open("w") as f:
        f.write('{"instance_id": "task-1", "prompt": "test"}\n')
        f.write('{"prompt": "missing instance_id"}\n')
        f.write('{"instance_id": "task-2", "prompt": "test"}\n')

    out_dir = tmp_path / "out"

    exit_code = main(
        [
            "--tasks",
            str(tasks_file),
            "--control-target",
            "https://control.example",
            "--treatment-target",
            "https://treatment.example",
            "--control-management-url",
            "https://control-mgmt.example",
            "--treatment-management-url",
            "https://treatment-mgmt.example",
            "--trials",
            "2",
            "--seed",
            "42",
            "--max-total-usd",
            "10.0",
            "--out",
            str(out_dir),
            "--claude-bin",
            "/usr/bin/claude",
            "--parent-model",
            "claude-sonnet-4-20250514",
            "--cheap-model",
            "claude-haiku-4-20250514",
            "--preflight-only",
        ]
    )

    assert exit_code != 0, "Should fail with malformed task records"
    assert not (out_dir / "study-plan.json").exists(), (
        "Should not write plan on malformed records"
    )


def test_preflight_rejects_empty_instance_id(tmp_path: Path):
    """Preflight must fail if instance_id is empty string."""
    from bench.agentic_subagent_cost.run_study import main

    tasks_file = tmp_path / "tasks.jsonl"
    with tasks_file.open("w") as f:
        f.write('{"instance_id": "", "prompt": "test"}\n')

    out_dir = tmp_path / "out"

    exit_code = main(
        [
            "--tasks",
            str(tasks_file),
            "--control-target",
            "https://control.example",
            "--treatment-target",
            "https://treatment.example",
            "--control-management-url",
            "https://control-mgmt.example",
            "--treatment-management-url",
            "https://treatment-mgmt.example",
            "--trials",
            "2",
            "--seed",
            "42",
            "--max-total-usd",
            "10.0",
            "--out",
            str(out_dir),
            "--claude-bin",
            "/usr/bin/claude",
            "--parent-model",
            "claude-sonnet-4-20250514",
            "--cheap-model",
            "claude-haiku-4-20250514",
            "--preflight-only",
        ]
    )

    assert exit_code != 0, "Should fail with empty instance_id"


def test_preflight_rejects_nonstring_instance_id(tmp_path: Path):
    """Preflight must fail if instance_id is not a string."""
    from bench.agentic_subagent_cost.run_study import main

    tasks_file = tmp_path / "tasks.jsonl"
    with tasks_file.open("w") as f:
        f.write('{"instance_id": 123, "prompt": "test"}\n')

    out_dir = tmp_path / "out"

    exit_code = main(
        [
            "--tasks",
            str(tasks_file),
            "--control-target",
            "https://control.example",
            "--treatment-target",
            "https://treatment.example",
            "--control-management-url",
            "https://control-mgmt.example",
            "--treatment-management-url",
            "https://treatment-mgmt.example",
            "--trials",
            "2",
            "--seed",
            "42",
            "--max-total-usd",
            "10.0",
            "--out",
            str(out_dir),
            "--claude-bin",
            "/usr/bin/claude",
            "--parent-model",
            "claude-sonnet-4-20250514",
            "--cheap-model",
            "claude-haiku-4-20250514",
            "--preflight-only",
        ]
    )

    assert exit_code != 0, "Should fail with non-string instance_id"
