"""Tests for arm summary and paired comparison analysis."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from analyze import SCHEMA, compare_study, main, summarize_run


def build_run_fixture(
    run_dir: Path,
    instance_id: str,
    *,
    success: bool = True,
    cost_usd: float = 0.01,
    seconds: float = 10.0,
    main_model: str = "model-x",
    sub_model: str | None = None,
    include_replay: bool = True,
    include_delegation: bool = True,
    replay_cost_match: bool = True,
    replay_model_match: bool = True,
    child_correlation: str = "exact",
    child_writes: bool = True,
    child_write_failed: bool = False,
    child_write_path: str | None = None,
    builder_type: str = "general-purpose",
    include_auxiliary: bool = False,
) -> None:
    """Build a synthetic run directory with configurable evidence."""
    run_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = run_dir / "tasks" / instance_id
    repo_dir.mkdir(parents=True, exist_ok=True)
    if child_write_path is None:
        child_write_path = str(repo_dir / "src" / "fix.py")

    # Result
    results = run_dir / "results"
    results.mkdir(exist_ok=True)
    result = {
        "instance_id": instance_id,
        "status": "done",
        "seconds": seconds,
        "session_ids": ["session-main"],
        "transcript_manifest": {
            "sessions": [
                {
                    "instance_id": instance_id,
                    "session_id": "session-main",
                    "status": "complete",
                    "files": ["parent.jsonl"],
                }
            ]
        },
    }
    (results / f"{instance_id}.json").write_text(json.dumps(result), encoding="utf-8")

    # Judge
    judge = run_dir / "judge-results.jsonl"
    judge.write_text(
        json.dumps({"instance_id": instance_id, "correct": success}) + "\n",
        encoding="utf-8",
    )

    # Request journal (with duplicate initial/final rows for collapse test)
    requests = run_dir / "requests"
    requests.mkdir(exist_ok=True)
    journal_initial = {
        "task": instance_id,
        "request_id": "req-001",
        "agent": "main",
        "agent_header": None,
        "agent_type": "main",
        "session_header": "session-main",
        "request_class": "chat.completions",
        "response_status": None,  # Initial has no status
        "selected_model": main_model,
        "selected_decision": "direct",
        "cost_usd": None,
        "cost_currency": None,
        "cost_source": None,
        "model_usage": None,
    }
    journal_final = {
        **journal_initial,
        "response_status": 200,
        "cost_usd": cost_usd,
        "cost_currency": "usd",
        "cost_source": "list-price",
        "model_usage": {"input_tokens": 100, "output_tokens": 50},
    }
    rows = [journal_initial, journal_final]

    if include_delegation and sub_model:
        sub_journal_initial = {
            "task": instance_id,
            "request_id": "req-002",
            "agent": "sub-123",
            "agent_header": "agent-123",
            "agent_type": "general-purpose",
            "session_header": "session-main",
            "request_class": "chat.completions",
            "response_status": None,
            "selected_model": sub_model,
            "selected_decision": "direct",
            "cost_usd": None,
            "cost_currency": None,
            "cost_source": None,
            "model_usage": None,
        }
        sub_journal_final = {
            **sub_journal_initial,
            "response_status": 200,
            "cost_usd": cost_usd * 0.5,
            "cost_currency": "usd",
            "cost_source": "list-price",
            "model_usage": {"input_tokens": 50, "output_tokens": 25},
        }
        rows.extend([sub_journal_initial, sub_journal_final])

    if include_auxiliary:
        rows.append(
            {
                "task": instance_id,
                "request_id": "req-token-count",
                "agent": "main",
                "agent_header": None,
                "agent_type": None,
                "request_class": "auxiliary",
                "path": "/v1/messages/count_tokens?beta=true",
                "response_status": 200,
                "selected_model": None,
                "selected_decision": None,
                "cost_usd": None,
                "cost_currency": None,
                "cost_source": None,
                "model_usage": None,
            }
        )

    (requests / f"{instance_id}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )

    # Router Replay
    replays = run_dir / "replays"
    replays.mkdir(exist_ok=True)
    if include_replay:
        replay_rows = [
            {
                "request_id": "req-001",
                "session_id": "session-main",
                "selected_model": main_model if replay_model_match else "other-model",
                "cost_usd": cost_usd if replay_cost_match else cost_usd * 1.5,
            }
        ]
        if include_delegation and sub_model:
            replay_rows.append(
                {
                    "request_id": "req-002",
                    "session_id": "session-main",
                    "selected_model": (
                        sub_model if replay_model_match else "other-sub-model"
                    ),
                    "cost_usd": (
                        cost_usd * 0.5 if replay_cost_match else cost_usd * 0.75
                    ),
                }
            )
        (replays / f"{instance_id}.jsonl").write_text(
            "\n".join(json.dumps(r) for r in replay_rows) + "\n", encoding="utf-8"
        )

    # Transcripts
    transcripts = run_dir / "transcripts"
    transcripts.mkdir(exist_ok=True)
    task_transcripts = transcripts / instance_id
    task_transcripts.mkdir(exist_ok=True)

    if include_delegation:
        parent = [
            {
                "type": "assistant",
                "uuid": "asst-1",
                "sessionId": "session-main",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool-1",
                            "name": "Agent",
                            "input": {"prompt": "help", "subagent_type": builder_type},
                        }
                    ],
                },
            },
            {
                "type": "user",
                "promptId": "prompt",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool-1",
                            "content": "ok",
                        }
                    ],
                },
                "toolUseResult": {
                    "agentId": "agent-123",
                    "agentType": builder_type,
                    "status": "completed",
                    "content": [{"type": "text", "text": "done"}],
                    "prompt": "help",
                    "totalToolUseCount": 1,
                },
            },
        ]
    else:
        # No delegation - just text response
        parent = [
            {
                "type": "user",
                "uuid": "u1",
                "sessionId": "session-main",
                "promptId": "p1",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "task"}],
                },
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "sessionId": "session-main",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done"}],
                },
            },
        ]

    (task_transcripts / "parent.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n", encoding="utf-8"
    )
    if include_delegation and child_correlation != "missing":
        child_session = (
            "session-main" if child_correlation == "exact" else "other-session"
        )
        child = [
            {
                "type": "user",
                "sessionId": child_session,
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "help"}],
                },
            },
        ]
        if child_writes:
            child.append(
                {
                    "type": "assistant",
                    "sessionId": child_session,
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "child-write",
                                "name": "Write",
                                "input": {
                                    "path": child_write_path,
                                    "content": "fixed",
                                },
                            }
                        ],
                    },
                }
            )
            child.append(
                {
                    "type": "user",
                    "sessionId": child_session,
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "child-write",
                                "is_error": child_write_failed,
                            }
                        ],
                    },
                }
            )
        child.append(
            {
                "type": "assistant",
                "sessionId": child_session,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done"}],
                },
            }
        )
        child_dir = task_transcripts / "parent" / "subagents"
        child_dir.mkdir(parents=True)
        (child_dir / "agent-agent-123.jsonl").write_text(
            "\n".join(json.dumps(r) for r in child) + "\n",
            encoding="utf-8",
        )

    manifest = {
        "sessions": [
            {
                "instance_id": instance_id,
                "session_id": "session-main",
                "status": "complete",
                "files": ["parent.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )


@pytest.mark.parametrize(
    "problem",
    ["different_child", "failed_write", "foreign_write_session", "auxiliary_request"],
)
def test_builder_requires_own_model_receipt_and_successful_write(
    tmp_path: Path, problem: str
) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(
        run, "task-1", sub_model="model-x", child_write_failed=problem == "failed_write"
    )
    if problem == "different_child":
        journal = run / "requests" / "task-1.jsonl"
        journal.write_text(journal.read_text().replace('"agent-123"', '"other-child"'))
    if problem == "auxiliary_request":
        journal = run / "requests" / "task-1.jsonl"
        rows = [json.loads(line) for line in journal.read_text().splitlines()]
        for row in rows:
            if row["request_id"] == "req-002":
                row["request_class"] = "auxiliary"
        journal.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    if problem == "foreign_write_session":
        child = run / "transcripts/task-1/parent/subagents/agent-agent-123.jsonl"
        rows = [json.loads(line) for line in child.read_text().splitlines()]
        for row in rows[1:-1]:
            row["sessionId"] = "different-session"
        child.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    assert not summarize_run(run)["tasks"][0]["eligible"]


@pytest.mark.parametrize(
    "problem", ["duplicate_journal", "duplicate_replay", "wrong_session"]
)
def test_request_accounting_requires_one_receipt_in_the_same_session(
    tmp_path: Path, problem: str
) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="model-x")
    path = (
        run
        / ("requests" if problem == "duplicate_journal" else "replays")
        / "task-1.jsonl"
    )
    lines = path.read_text().splitlines()
    if problem == "wrong_session":
        lines[-1] = lines[-1].replace('"session-main"', '"other-session"')
    else:
        lines.append(lines[-1])
    path.write_text("\n".join(lines) + "\n")
    assert not summarize_run(run)["tasks"][0]["cost_complete"]


@pytest.mark.parametrize("problem", ["duplicate", "unplanned"])
def test_study_rejects_duplicate_and_unplanned_legs(
    tmp_path: Path, problem: str
) -> None:
    control = tmp_path / "control-trial-01"
    treatment = tmp_path / "treatment-trial-01"
    for run in (control, treatment):
        build_run_fixture(run, "task-1", sub_model="model-x")
    controls = [control, control] if problem == "duplicate" else [control]
    expected = {("task-1" if problem == "duplicate" else "task-2", "01")}
    with pytest.raises(ValueError, match=problem):
        compare_study(
            controls, [treatment], tmp_path / "out.json", expected_pairs=expected
        )


def test_one_win_in_eight_tasks_does_not_establish_non_inferiority(
    tmp_path: Path,
) -> None:
    arms = {"control": [], "treatment": []}
    for arm, runs in arms.items():
        for index in range(8):
            run = tmp_path / arm / "trial-01" / f"task-{index}"
            build_run_fixture(
                run,
                f"task-{index}",
                sub_model="model-x",
                success=index != 0 or arm == "treatment",
            )
            runs.append(run)

    comparison = compare_study(
        arms["control"], arms["treatment"], tmp_path / "out.json"
    )

    assert comparison["aggregates"]["success_delta"] == pytest.approx(12.5)
    assert comparison["recommendation"]["success_non_inferior"] is False


@pytest.mark.parametrize("invalid_cost", [None, -0.01, "NaN", "Infinity"])
def test_incomplete_cost_does_not_change_success(tmp_path: Path, invalid_cost) -> None:
    control = tmp_path / "control-trial-01"
    treatment = tmp_path / "treatment-trial-01"
    second_control = tmp_path / "control-trial-02"
    second_treatment = tmp_path / "treatment-trial-02"
    build_run_fixture(control, "task-1", sub_model="model-x")
    build_run_fixture(treatment, "task-1", success=False, sub_model="model-x")
    build_run_fixture(second_control, "task-1", success=False, sub_model="model-x")
    build_run_fixture(second_treatment, "task-1", sub_model="model-x")
    path = treatment / "replays" / "task-1.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[0]["cost_usd"] = invalid_cost
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    journal = treatment / "requests" / "task-1.jsonl"
    rows = [json.loads(line) for line in journal.read_text().splitlines()]
    for row in rows:
        if row["request_id"] == "req-001":
            row["cost_usd"] = None
    journal.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    comparison = compare_study(
        [control, second_control], [treatment, second_treatment], tmp_path / "out.json"
    )

    assert comparison["scored_pairs"][0]["treatment_success"] is False
    assert comparison["aggregates"]["success_delta"] == 0
    assert [pair["trial"] for pair in comparison["paired_tasks"]] == ["02"]


def test_summarize_joins_journal_replay_judge_and_transcript(tmp_path: Path) -> None:
    """Test that summarize_run joins results, journal, Replay, judge, and transcript data."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(
        run, "test-task-1", success=True, cost_usd=0.01, sub_model="sub-model-y"
    )

    summary = summarize_run(run, parent_model="model-x")

    assert summary["schema"] == SCHEMA
    assert "run_id" in summary
    assert len(summary["tasks"]) == 1

    task = summary["tasks"][0]
    assert task["instance_id"] == "test-task-1"
    assert task["success"] is True
    assert task["wall_s"] == pytest.approx(10.0)
    assert task["router_cost_usd"] > 0
    assert task["cost_complete"] is True
    assert task["replay_complete"] is True
    assert task["eligible"] is True
    assert task["subagent_count"] == 1
    assert task["main_request_count"] == 1
    assert task["subagent_request_count"] == 1


def test_duplicate_journal_rows_collapse_by_request_id(tmp_path: Path) -> None:
    """Test that duplicate journal rows (initial + final) are collapsed to final outcome."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    # Should count each request once (not double from initial+final)
    assert task["main_request_count"] == 1
    assert task["subagent_request_count"] == 1


def test_missing_replay_invalidates_cost_accounting(tmp_path: Path) -> None:
    """Test that missing Replay records make cost accounting incomplete."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", include_replay=False, sub_model="sub-y")

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["replay_complete"] is False
    assert task["cost_complete"] is False


@pytest.mark.parametrize("billable", [False, True])
def test_auxiliary_token_count_does_not_invalidate_replay_accounting(
    tmp_path: Path,
    billable: bool,
) -> None:
    """Join auxiliary messages for cost and exclude token counting and routing attribution."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(
        run,
        "task-1",
        sub_model="sub-y",
        include_auxiliary=True,
    )

    if billable:
        journal = run / "requests" / "task-1.jsonl"
        replay = run / "replays" / "task-1.jsonl"
        j = {
            **json.loads(journal.read_text().splitlines()[1]),
            "request_id": "req-auxiliary",
            "request_class": "auxiliary",
            "path": "/v1/messages",
            "selected_model": "aux-model",
            "cost_usd": 0.005,
        }
        r = {
            **json.loads(replay.read_text().splitlines()[0]),
            "request_id": "req-auxiliary",
            "selected_model": "aux-model",
            "actual_cost": 0.005,
        }
        for path, row in [(journal, j), (replay, r)]:
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["replay_complete"] is True
    assert task["cost_complete"] is True
    assert task["main_request_count"] == 1
    assert task["subagent_request_count"] == 1
    assert task["router_cost_usd"] == pytest.approx(0.020 if billable else 0.015)


def test_journal_replay_disagreement_fails_evidence_check(tmp_path: Path) -> None:
    """Test that journal/Replay model or cost disagreement is reported as an evidence error."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(
        run,
        "task-1",
        replay_model_match=False,
        replay_cost_match=False,
        sub_model="sub-y",
    )

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["cost_complete"] is False
    assert len(task.get("evidence_errors", [])) > 0
    assert any("!=" in err for err in task.get("evidence_errors", []))


def test_comparison_pairs_same_task_and_trial(tmp_path: Path) -> None:
    """Test that compare_study pairs tasks with matching (instance_id, trial)."""
    control = tmp_path / "control-trial-01"
    treatment = tmp_path / "treatment-trial-01"

    build_run_fixture(control, "shared-task", cost_usd=0.02, sub_model="sub-y")
    build_run_fixture(treatment, "shared-task", cost_usd=0.015, sub_model="sub-y")

    output = tmp_path / "comparison.json"
    comparison = compare_study(
        [control], [treatment], output, seed=12345, parent_model="model-x"
    )

    assert comparison["schema"] == SCHEMA
    assert len(comparison["paired_tasks"]) == 1
    pair = comparison["paired_tasks"][0]
    assert pair["instance_id"] == "shared-task"
    assert pair["trial"] == "01"


def test_multiple_trials_do_not_overwrite(tmp_path: Path) -> None:
    """Test that tasks with same instance_id but different trials remain separate."""
    expected_trials = ["01", "02"]
    runs = []
    for arm in ["control", "treatment"]:
        for trial in expected_trials:
            run = tmp_path / f"{arm}-trial-{trial}"
            build_run_fixture(run, "shared-task", sub_model="sub-y")
            runs.append(run)

    output = tmp_path / "comparison.json"
    comparison = compare_study(
        runs[:2], runs[2:], output, seed=12345, parent_model="model-x"
    )

    assert len(comparison["paired_tasks"]) == len(expected_trials)
    trials = {p["trial"] for p in comparison["paired_tasks"]}
    assert trials == set(expected_trials)


def test_nested_task_directories_keep_trials_separate(tmp_path: Path) -> None:
    """The study runner stores one task below each arm/trial directory."""
    control = []
    treatment = []
    for arm, directories in (("control", control), ("treatment", treatment)):
        for trial in ["01", "02"]:
            for task in ["task-a", "task-b"]:
                run = tmp_path / arm / f"trial-{trial}" / task
                build_run_fixture(run, task, sub_model="sub-y")
                directories.append(run)

    output = tmp_path / "comparison.json"
    comparison = compare_study(
        control, treatment, output, seed=12345, parent_model="model-x"
    )

    assert len(comparison["paired_tasks"]) == len(control)
    assert {pair["trial"] for pair in comparison["paired_tasks"]} == {"01", "02"}


def test_comparison_lists_incomplete_pairs_as_excluded(tmp_path: Path) -> None:
    control = tmp_path / "control" / "trial-01" / "task-a"
    treatment = tmp_path / "treatment" / "trial-01" / "task-a"
    build_run_fixture(control, "task-a", include_replay=False, sub_model="sub-y")
    build_run_fixture(treatment, "task-a", sub_model="sub-y")

    comparison = compare_study(
        [control],
        [treatment],
        tmp_path / "comparison.json",
        seed=12345,
        parent_model="model-x",
    )

    assert comparison["paired_tasks"] == []
    assert comparison["excluded_pairs"] == [
        {
            "instance_id": "task-a",
            "trial": "01",
            "control": "cost evidence incomplete",
            "treatment": None,
        }
    ]


def test_comparison_excludes_pairs_without_judge_results(tmp_path: Path) -> None:
    control = tmp_path / "control" / "trial-01" / "task-a"
    treatment = tmp_path / "treatment" / "trial-01" / "task-a"
    build_run_fixture(control, "task-a", sub_model="sub-y")
    build_run_fixture(treatment, "task-a", sub_model="sub-y")
    (control / "judge-results.jsonl").unlink()

    comparison = compare_study(
        [control],
        [treatment],
        tmp_path / "comparison.json",
        parent_model="model-x",
    )

    assert comparison["paired_tasks"] == []
    assert comparison["excluded_pairs"] == [
        {
            "instance_id": "task-a",
            "trial": "01",
            "control": "judge evidence incomplete",
            "treatment": None,
        }
    ]


def test_comparison_excludes_model_protection_failures(tmp_path: Path) -> None:
    control = tmp_path / "control" / "trial-01" / "task-a"
    treatment = tmp_path / "treatment" / "trial-01" / "task-a"
    build_run_fixture(control, "task-a", main_model="other-model", sub_model="sub-y")
    build_run_fixture(treatment, "task-a", sub_model="sub-y")

    comparison = compare_study(
        [control],
        [treatment],
        tmp_path / "comparison.json",
        parent_model="model-x",
    )

    assert comparison["paired_tasks"] == []
    assert comparison["excluded_pairs"][0]["control"] == (
        "agent model protection incomplete"
    )


def test_comparison_reports_a_run_missing_from_one_arm(tmp_path: Path) -> None:
    control = tmp_path / "control" / "trial-01" / "task-a"
    build_run_fixture(control, "task-a", sub_model="sub-y")

    comparison = compare_study(
        [control],
        [],
        tmp_path / "comparison.json",
        parent_model="model-x",
    )

    assert comparison["excluded_pairs"] == [
        {
            "instance_id": "task-a",
            "trial": "01",
            "control": None,
            "treatment": "missing run",
        }
    ]


def test_recommendation_requires_every_planned_pair(tmp_path: Path) -> None:
    control = tmp_path / "control" / "trial-01" / "task-a"
    treatment = tmp_path / "treatment" / "trial-01" / "task-a"
    build_run_fixture(control, "task-a", sub_model="sub-y")
    build_run_fixture(treatment, "task-a", sub_model="sub-y")

    comparison = compare_study(
        [control],
        [treatment],
        tmp_path / "comparison.json",
        parent_model="model-x",
        expected_pairs={("task-a", "01"), ("task-b", "01")},
    )

    assert comparison["recommendation"]["planned_pairs_complete"] is False
    assert comparison["recommendation"]["default_routing_safe"] is False


def test_comparison_enforces_the_expected_subagent_model(tmp_path: Path) -> None:
    control = tmp_path / "control" / "trial-01" / "task-a"
    treatment = tmp_path / "treatment" / "trial-01" / "task-a"
    build_run_fixture(control, "task-a", sub_model="model-x")
    build_run_fixture(treatment, "task-a", sub_model="model-x")

    comparison = compare_study(
        [control],
        [treatment],
        tmp_path / "comparison.json",
        parent_model="model-x",
        control_subagent_model="model-x",
        treatment_subagent_model="cheap-model",
    )

    assert comparison["paired_tasks"] == []
    assert comparison["excluded_pairs"][0]["treatment"] == ("unexpected subagent model")


def test_missing_judge_stays_unjudged(tmp_path: Path) -> None:
    """Test that missing judge evidence stays None, not False."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")

    # Remove judge file
    (run / "judge-results.jsonl").unlink()

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["success"] is None


def test_summary_accepts_judge_agentic_case_id(tmp_path: Path) -> None:
    """judge-agentic writes case_id while the official report names the task."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")
    (run / "judge-results.jsonl").write_text(
        json.dumps({"case_id": "task-1", "correct": True}) + "\n"
    )

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["success"] is True


def test_summary_reads_actual_cost_and_replay_token_usage(tmp_path: Path) -> None:
    """Router Replay actual cost and token counters are the primary accounting source."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1")
    replay_path = run / "replays" / "task-1.jsonl"
    replay = json.loads(replay_path.read_text(encoding="utf-8").splitlines()[0])
    replay.pop("cost_usd")
    replay["actual_cost"] = 0.01
    replay["prompt_tokens"] = 100
    replay["completion_tokens"] = 50
    replay_path.write_text(json.dumps(replay) + "\n", encoding="utf-8")

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["router_cost_usd"] == pytest.approx(0.01)
    assert task["list_price_cost_usd"] == pytest.approx(
        100 * 3.0 / 1_000_000 + 50 * 15.0 / 1_000_000
    )
    assert task["cost_complete"] is True


def test_summary_uses_list_price_for_each_selected_model(tmp_path: Path) -> None:
    """Sonnet and Haiku requests must use their own list-price rates."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(
        run,
        "task-1",
        main_model="claude-sonnet-5-5",
        sub_model="claude-haiku-5-5",
    )

    task = summarize_run(run, parent_model="claude-sonnet-5-5")["tasks"][0]

    expected = (
        100 * 2.0 / 1_000_000
        + 50 * 10.0 / 1_000_000
        + 50 * 0.1 / 1_000_000
        + 25 * 0.5 / 1_000_000
    )
    assert task["list_price_cost_usd"] == pytest.approx(expected)
    assert task["cost_complete"] is True


def test_summary_does_not_report_partial_router_cost(tmp_path: Path) -> None:
    """Unknown replay cost makes the whole task cost unknown, never partial."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")
    replay_path = run / "replays" / "task-1.jsonl"
    rows = [
        json.loads(line)
        for line in replay_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows[0]["actual_cost"] = rows[0].pop("cost_usd")
    rows[1]["actual_cost"] = None
    rows[1].pop("cost_usd")
    replay_path.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n",
        encoding="utf-8",
    )

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["router_cost_usd"] is None
    assert task["cost_complete"] is False


def test_task_with_no_delegations_is_reported_ineligible(tmp_path: Path) -> None:
    """Test that a task with no delegations is marked ineligible."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-no-delegation", include_delegation=False)

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["eligible"] is False
    assert task["subagent_count"] == 0


def test_exact_builder_with_child_write_is_eligible(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["eligible"] is True


def test_builder_without_child_write_is_ineligible(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y", child_writes=False)

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["eligible"] is False


def test_ambiguous_builder_child_is_ineligible(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y", child_correlation="ambiguous")

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["eligible"] is False


def test_exact_non_builder_child_is_ineligible(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y", builder_type="Explore")

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["eligible"] is False


def test_manifest_file_entries_use_their_path_field(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")
    manifest_path = run / "transcripts" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sessions"][0]["files"] = [
        {"path": "parent.jsonl", "sha256": "a" * 64, "size": 123}
    ]
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["eligible"] is True
    assert task["subagent_count"] == 1


def test_agent_with_multiple_selected_models_fails_protection_check(
    tmp_path: Path,
) -> None:
    """Test that an agent using multiple models fails protection check."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    # Create a fixture where main agent uses two different models
    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
        "transcript_manifest": {
            "sessions": [
                {
                    "instance_id": "task-1",
                    "session_id": "s",
                    "status": "complete",
                    "files": ["parent.jsonl"],
                }
            ]
        },
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Two main requests with different models
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "request_class": "chat.completions",
            "response_status": 200,
            "selected_model": "model-a",
            "cost_usd": 0.01,
            "cost_currency": "usd",
            "cost_source": "list-price",
            "model_usage": {"input_tokens": 10, "output_tokens": 5},
        },
        {
            "task": "task-1",
            "request_id": "r2",
            "agent": "main",
            "agent_type": "main",
            "request_class": "chat.completions",
            "response_status": 200,
            "selected_model": "model-b",
            "cost_usd": 0.01,
            "cost_currency": "usd",
            "cost_source": "list-price",
            "model_usage": {"input_tokens": 10, "output_tokens": 5},
        },
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    replay_rows = [
        {"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01},
        {"request_id": "r2", "selected_model": "model-b", "cost_usd": 0.01},
    ]
    (replays / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in replay_rows) + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Agent",
                        "input": {"prompt": "help", "subagent_type": "general-purpose"},
                    }
                ],
            },
        },
        {
            "type": "user",
            "promptId": "p1",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}
                ],
            },
            "toolUseResult": {
                "agentId": "a1",
                "agentType": "general-purpose",
                "status": "completed",
                "content": [{"type": "text", "text": "done"}],
                "prompt": "help",
                "totalToolUseCount": 1,
            },
        },
    ]
    (transcripts / "task-1" / "parent.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["parent.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["agent_protection_ok"] is False
    assert len(task.get("task_errors", [])) > 0
    assert any("multiple models" in err.lower() for err in task.get("task_errors", []))


def test_agent_with_zero_selected_models_does_not_pass_protection(
    tmp_path: Path,
) -> None:
    """Test that an agent with no observed models is reported but not a pass."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
        "transcript_manifest": {
            "sessions": [
                {
                    "instance_id": "task-1",
                    "session_id": "s",
                    "status": "complete",
                    "files": ["parent.jsonl"],
                }
            ]
        },
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    # Empty journal and replay
    requests = run / "requests"
    requests.mkdir()
    (requests / "task-1.jsonl").write_text("")

    replays = run / "replays"
    replays.mkdir()
    (replays / "task-1.jsonl").write_text("")

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Agent",
                        "input": {"prompt": "help", "subagent_type": "general-purpose"},
                    }
                ],
            },
        },
        {
            "type": "user",
            "promptId": "p1",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}
                ],
            },
            "toolUseResult": {
                "agentId": "a1",
                "agentType": "general-purpose",
                "status": "completed",
                "content": [{"type": "text", "text": "done"}],
                "prompt": "help",
                "totalToolUseCount": 1,
            },
        },
    ]
    (transcripts / "task-1" / "parent.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["parent.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    # Agent with zero models: reported but not a failure
    # Cost incomplete due to no journal rows
    assert task["cost_complete"] is False


def test_main_agent_selected_model_must_match_the_parent_model(tmp_path: Path) -> None:
    """Test that main agent using a model other than the configured parent fails check."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", main_model="wrong-model", sub_model="sub-y")

    summary = summarize_run(run, parent_model="expected-model")
    task = summary["tasks"][0]

    assert len(task.get("task_errors", [])) > 0
    assert any(
        "parent model" in err.lower() or "instead of" in err.lower()
        for err in task.get("task_errors", [])
    )


def test_paired_success_delta_and_cost_ratio_have_fixed_seed_bootstrap_ci(
    tmp_path: Path,
) -> None:
    """Test that bootstrap CI is deterministic with a fixed seed."""
    control = tmp_path / "control-trial-01"
    treatment = tmp_path / "treatment-trial-01"

    build_run_fixture(control, "task-1", cost_usd=0.02, sub_model="sub-y")
    build_run_fixture(treatment, "task-1", cost_usd=0.015, sub_model="sub-y")

    output1 = tmp_path / "comparison1.json"
    output2 = tmp_path / "comparison2.json"

    comp1 = compare_study(
        [control], [treatment], output1, seed=99999, parent_model="model-x"
    )
    comp2 = compare_study(
        [control], [treatment], output2, seed=99999, parent_model="model-x"
    )

    assert comp1["aggregates"]["cost_ratio_ci"] == comp2["aggregates"]["cost_ratio_ci"]
    assert comp1["aggregates"]["success_delta"] == 0.0
    assert comp1["aggregates"]["success_delta_ci"] == (None, None)
    assert comp1["recommendation"]["success_non_inferior"] is False


def test_bootstrap_resamples_tasks_not_independent_trials(tmp_path: Path) -> None:
    """Repeated trials from one task must stay in the same bootstrap cluster."""
    control: list[Path] = []
    treatment: list[Path] = []
    for task, treatment_cost in (("task-a", 0.1), ("task-b", 1.0), ("task-c", 1.0)):
        for trial in ("01", "02"):
            c_dir = tmp_path / "control" / f"trial-{trial}" / task
            t_dir = tmp_path / "treatment" / f"trial-{trial}" / task
            build_run_fixture(c_dir, task, cost_usd=1.0, sub_model="sub-y")
            build_run_fixture(t_dir, task, cost_usd=treatment_cost, sub_model="sub-y")
            control.append(c_dir)
            treatment.append(t_dir)

    comparison = compare_study(
        control,
        treatment,
        tmp_path / "comparison.json",
        seed=12345,
        parent_model="model-x",
    )

    lower, upper = comparison["aggregates"]["cost_ratio_ci"]
    assert lower == pytest.approx(0.1)
    assert upper == pytest.approx(1.0)


def test_task_summary_includes_explicit_verdict_counts(tmp_path: Path) -> None:
    """Important 2: Expose rework_count, kept_count, verified_count, unknown_count."""
    run = tmp_path / "verdict-counts"
    run.mkdir()

    # Create basic run structure with build_run_fixture
    build_run_fixture(
        run,
        "inst-verdict",
        success=True,
        cost_usd=0.10,
        main_model="model-x",
        sub_model="sub-y",
    )

    # Now create proper child transcripts for 4 delegations
    inst_tr = run / "transcripts" / "inst-verdict"
    sub_dir = inst_tr / "parent" / "subagents"
    sub_dir.mkdir(parents=True, exist_ok=True)

    # Child 1: writes file1.py (will be reworked by parent)
    (sub_dir / "agent-child1.jsonl").write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "task1"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "w1",
                            "name": "Write",
                            "input": {"path": "file1.py", "content": "code1"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done1"}],
                },
            }
        )
        + "\n"
    )

    # Child 2: writes file2.py (will be kept by parent)
    (sub_dir / "agent-child2.jsonl").write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "task2"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "w2",
                            "name": "Write",
                            "input": {"path": "file2.py", "content": "code2"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done2"}],
                },
            }
        )
        + "\n"
    )

    # Child 3: writes file3.py (will be verified by parent)
    (sub_dir / "agent-child3.jsonl").write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "task3"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "w3",
                            "name": "Write",
                            "input": {"path": "file3.py", "content": "code3"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done3"}],
                },
            }
        )
        + "\n"
    )

    # Child 4: writes file4.py (parent will use shell, making it unknown)
    (sub_dir / "agent-child4.jsonl").write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "task4"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "w4",
                            "name": "Write",
                            "input": {"path": "file4.py", "content": "code4"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done4"}],
                },
            }
        )
        + "\n"
    )

    # Create parent transcript with 4 delegations and proper responses
    parent_tr = inst_tr / "parent.jsonl"
    parent_tr.write_text(
        # Delegation 1: rework (parent writes same file)
        json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "spawn1",
                            "name": "Agent",
                            "input": {"prompt": "task1"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "spawn1"}],
                },
                "toolUseResult": {
                    "agentId": "child1",
                    "prompt": "task1",
                    "content": [{"type": "text", "text": "done1"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "pw1",
                            "name": "Write",
                            "input": {"path": "file1.py", "content": "better1"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Fixed it"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {"role": "user", "content": "continue"},
            }
        )
        + "\n"
        +
        # Delegation 2: kept (parent answers without touching child files)
        json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "spawn2",
                            "name": "Agent",
                            "input": {"prompt": "task2"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "spawn2"}],
                },
                "toolUseResult": {
                    "agentId": "child2",
                    "prompt": "task2",
                    "content": [{"type": "text", "text": "done2"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Looks good"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {"role": "user", "content": "continue"},
            }
        )
        + "\n"
        +
        # Delegation 3: verified (parent reads child file)
        json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "spawn3",
                            "name": "Agent",
                            "input": {"prompt": "task3"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "spawn3"}],
                },
                "toolUseResult": {
                    "agentId": "child3",
                    "prompt": "task3",
                    "content": [{"type": "text", "text": "done3"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "pr3",
                            "name": "Read",
                            "input": {"path": "file3.py"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Verified"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {"role": "user", "content": "continue"},
            }
        )
        + "\n"
        +
        # Delegation 4: unknown (parent runs shell)
        json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "spawn4",
                            "name": "Agent",
                            "input": {"prompt": "task4"},
                        }
                    ],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": "s1",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "spawn4"}],
                },
                "toolUseResult": {
                    "agentId": "child4",
                    "prompt": "task4",
                    "content": [{"type": "text", "text": "done4"}],
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "sessionId": "s1",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "psh4",
                            "name": "Bash",
                            "input": {"cmd": "test"},
                        }
                    ],
                },
            }
        )
        + "\n"
    )

    # Update manifest to point to this parent
    manifest = {
        "sessions": [
            {
                "instance_id": "inst-verdict",
                "session_id": "s1",
                "status": "complete",
                "files": ["parent.jsonl"],
            }
        ]
    }
    (run / "transcripts" / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-x")
    task = summary["tasks"][0]

    assert task["rework_count"] == 1
    assert task["kept_count"] == 1
    assert task["verified_count"] == 1
    assert task["unknown_count"] == 1
    assert task["subagent_count"] == len(task["verdicts"])


def test_recommendation_gate_checks_cost_ci_upper_bound(tmp_path: Path) -> None:
    """Important 3: Recommendation eligible only when cost-ratio 95% CI upper < 0.80."""
    control = []
    treatment = []
    for i in range(10):
        c_dir = tmp_path / f"control-{i}"
        c_dir.mkdir()
        build_run_fixture(
            c_dir, f"task{i}", cost_usd=1.0, seconds=10.0, sub_model="sub-y"
        )
        control.append(c_dir)

        t_dir = tmp_path / f"treatment-{i}"
        t_dir.mkdir()
        build_run_fixture(
            t_dir, f"task{i}", cost_usd=0.20, seconds=8.0, sub_model="sub-y"
        )
        treatment.append(t_dir)

    out = tmp_path / "comparison.json"
    result = compare_study(control, treatment, out, seed=12345, parent_model="model-x")

    assert "recommendation" in result
    rec = result["recommendation"]
    assert "cost_savings_eligible" in rec
    assert "rework_acceptable" in rec
    assert "study_conclusive" in rec
    assert "success_non_inferior" in rec
    assert "default_routing_safe" in rec
    assert rec["cost_savings_eligible"] is True


def test_success_non_inferiority_uses_ci_lower_bound(tmp_path: Path) -> None:
    """A five-point point estimate is not sufficient when its CI crosses the margin."""
    control: list[Path] = []
    treatment: list[Path] = []
    for i in range(20):
        c_dir = tmp_path / "control" / f"task-{i}"
        t_dir = tmp_path / "treatment" / f"task-{i}"
        build_run_fixture(c_dir, f"task-{i}", success=True, sub_model="sub-y")
        build_run_fixture(
            t_dir,
            f"task-{i}",
            success=i != 0,
            sub_model="sub-y",
        )
        control.append(c_dir)
        treatment.append(t_dir)

    comparison = compare_study(
        control,
        treatment,
        tmp_path / "comparison.json",
        seed=12345,
        parent_model="model-x",
    )

    assert comparison["aggregates"]["success_delta"] == pytest.approx(-5.0)
    assert comparison["recommendation"]["success_non_inferior"] is False


def test_parent_transcript_lookup_uses_uuid_filename(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="model-x")
    transcripts = run / "transcripts"
    task = transcripts / "task-1"
    (task / "parent.jsonl").rename(task / "abc-123-def.jsonl")
    (task / "parent").rename(task / "abc-123-def")
    manifest = transcripts / "manifest.json"
    manifest.write_text(
        manifest.read_text().replace('"parent.jsonl"', '"abc-123-def.jsonl"')
    )

    assert summarize_run(run)["tasks"][0]["eligible"]


def test_journal_model_usage_parses_string_header_format(tmp_path: Path) -> None:
    """Defect 2: Journal model_usage is 'in=100,out=50' string, not dict."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Real string format from test_agentic_driver.py:765
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": "0.01",
            "model_usage": "in=100,out=50",
        }  # String, not dict
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    (replays / "task-1.jsonl").write_text(
        json.dumps({"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01})
        + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "done"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # List price should be computed from parsed string: (100*3 + 50*15)/1M = 0.00105
    assert task["list_price_cost_usd"] > 0
    expected = (100 * 3.0 + 50 * 15.0) / 1_000_000  # 0.00105
    assert task["list_price_cost_usd"] == pytest.approx(expected, rel=0, abs=1e-9)


def test_subagent_identity_uses_agent_header_not_generic_sub(tmp_path: Path) -> None:
    """Defect 3: Per-agent grouping must use agent_header (journal 'agent'), not generic 'sub'."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Main uses model-a, subagent1 uses model-b, subagent2 uses model-c
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": 0.01,
            "model_usage": "in=10,out=5",
        },
        {
            "task": "task-1",
            "request_id": "r2",
            "agent": "sub-agent-1",
            "agent_type": "subagent",
            "selected_model": "model-b",
            "cost_usd": 0.005,
            "model_usage": "in=10,out=5",
        },
        {
            "task": "task-1",
            "request_id": "r3",
            "agent": "sub-agent-2",
            "agent_type": "subagent",
            "selected_model": "model-c",
            "cost_usd": 0.005,
            "model_usage": "in=10,out=5",
        },
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    replay_rows = [
        {"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01},
        {"request_id": "r2", "selected_model": "model-b", "cost_usd": 0.005},
        {"request_id": "r3", "selected_model": "model-c", "cost_usd": 0.005},
    ]
    (replays / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in replay_rows) + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # Must track three separate agents: main, sub-agent-1, sub-agent-2
    assert set(task["selected_models_by_agent"]) == {
        "main",
        "sub-agent-1",
        "sub-agent-2",
    }
    assert task["selected_models_by_agent"]["main"] == ["model-a"]
    assert task["selected_models_by_agent"]["sub-agent-1"] == ["model-b"]
    assert task["selected_models_by_agent"]["sub-agent-2"] == ["model-c"]

    # Main request count checks agent_type == "main"
    assert task["main_request_count"] == 1
    assert task["subagent_request_count"] == len(task["selected_models_by_agent"]) - 1


def test_subagent_with_two_models_fails_protection(tmp_path: Path) -> None:
    """Defect 3b: Same agent_header with two models must fail protection."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Same agent "sub-agent-1" uses two different models
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": 0.01,
            "model_usage": "in=10,out=5",
        },
        {
            "task": "task-1",
            "request_id": "r2",
            "agent": "sub-agent-1",
            "agent_type": "subagent",
            "selected_model": "model-b",
            "cost_usd": 0.005,
            "model_usage": "in=10,out=5",
        },
        {
            "task": "task-1",
            "request_id": "r3",
            "agent": "sub-agent-1",
            "agent_type": "subagent",
            "selected_model": "model-c",
            "cost_usd": 0.005,
            "model_usage": "in=10,out=5",
        },
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    replay_rows = [
        {"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01},
        {"request_id": "r2", "selected_model": "model-b", "cost_usd": 0.005},
        {"request_id": "r3", "selected_model": "model-c", "cost_usd": 0.005},
    ]
    (replays / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in replay_rows) + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # Protection must fail because sub-agent-1 used two models
    assert task["agent_protection_ok"] is False
    assert len(task["task_errors"]) > 0
    assert any(
        "sub-agent-1" in err and "multiple models" in err.lower()
        for err in task["task_errors"]
    )


def test_zero_selected_model_agent_appends_task_error_and_fails_protection(
    tmp_path: Path,
) -> None:
    """Defect 4: Agent with zero selected models must append task_error and set agent_protection_ok=False."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    # Empty journal - no model evidence
    requests = run / "requests"
    requests.mkdir()
    (requests / "task-1.jsonl").write_text("")

    replays = run / "replays"
    replays.mkdir()
    (replays / "task-1.jsonl").write_text("")

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # Must fail protection and report error
    assert task["agent_protection_ok"] is False
    assert len(task["task_errors"]) > 0
    assert any(
        "no model" in err.lower() or "zero model" in err.lower()
        for err in task["task_errors"]
    )


def test_list_price_totals_reported_in_paired_comparison(tmp_path: Path) -> None:
    """Additional requirement: Report list-price totals separately in paired comparison."""
    control = tmp_path / "control"
    control.mkdir()
    treatment = tmp_path / "treatment"
    treatment.mkdir()

    for arm_dir in [control, treatment]:
        results = arm_dir / "results"
        results.mkdir()
        result = {
            "instance_id": "task-1",
            "status": "done",
            "seconds": 10,
            "session_ids": ["s"],
        }
        (results / "task-1.json").write_text(json.dumps(result))

        (arm_dir / "judge-results.jsonl").write_text(
            json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
        )

        requests = arm_dir / "requests"
        requests.mkdir()
        rows = [
            {
                "task": "task-1",
                "request_id": "r1",
                "agent": "main",
                "agent_type": "main",
                "selected_model": "model-a",
                "cost_usd": "0.01",
                "model_usage": "in=100,out=50",
            }
        ]
        (requests / "task-1.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n"
        )

        replays = arm_dir / "replays"
        replays.mkdir()
        (replays / "task-1.jsonl").write_text(
            json.dumps(
                {"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01}
            )
            + "\n"
        )

        transcripts = arm_dir / "transcripts"
        transcripts.mkdir()
        (transcripts / "task-1").mkdir()
        parent = [
            {
                "type": "assistant",
                "uuid": "a1",
                "sessionId": "s",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "ok"}],
                },
            }
        ]
        (transcripts / "task-1" / "s.jsonl").write_text(
            "\n".join(json.dumps(r) for r in parent) + "\n"
        )
        manifest = {
            "sessions": [
                {
                    "instance_id": "task-1",
                    "session_id": "s",
                    "status": "complete",
                    "files": ["s.jsonl"],
                }
            ]
        }
        (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    comparison = compare_study([control], [treatment], tmp_path / "output.json")

    # Must include list_price_cost_ratio
    assert "list_price_cost_ratio" in comparison
    assert "list_price_cost_ratio_ci" in comparison


def test_normalize_numeric_string_vs_numeric_cost(tmp_path: Path) -> None:
    """Additional requirement: '0.01' and 0.01 must compare as equivalent."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Journal has string cost
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": "0.01",
            "model_usage": "in=100,out=50",
        }
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    # Replay has numeric cost
    (replays / "task-1.jsonl").write_text(
        json.dumps({"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01})
        + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # No evidence errors - string vs numeric must normalize
    assert len(task["evidence_errors"]) == 0
    assert task["cost_complete"] is True


def test_unparsable_model_usage_makes_list_price_incomplete(tmp_path: Path) -> None:
    """Blocker 2: Unparsable model_usage must make list_price_complete=False and cost_complete=False."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Journal has unparsable model_usage (malformed string)
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": 0.01,
            "model_usage": "garbage",
        }
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    (replays / "task-1.jsonl").write_text(
        json.dumps({"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01})
        + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # Must have incomplete cost accounting
    assert task["cost_complete"] is False


def test_missing_token_usage_makes_list_price_incomplete(tmp_path: Path) -> None:
    """Missing usage is not evidence of a zero-cost standardized call."""
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")

    requests_path = run / "requests" / "task-1.jsonl"
    request_rows = [
        json.loads(line)
        for line in requests_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for row in request_rows:
        row["model_usage"] = None
    requests_path.write_text(
        "\n".join(json.dumps(row) for row in request_rows) + "\n",
        encoding="utf-8",
    )

    replay_path = run / "replays" / "task-1.jsonl"
    replay_rows = [
        json.loads(line)
        for line in replay_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for row in replay_rows:
        row.pop("prompt_tokens", None)
        row.pop("completion_tokens", None)
    replay_path.write_text(
        "\n".join(json.dumps(row) for row in replay_rows) + "\n",
        encoding="utf-8",
    )

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["list_price_complete"] is False
    assert task["cost_complete"] is False


def test_child_write_outside_task_repository_is_ineligible(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    scratch_path = str(tmp_path / "scratch" / "fix.py")
    build_run_fixture(
        run,
        "task-1",
        sub_model="sub-y",
        child_write_path=scratch_path,
    )

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["eligible"] is False


def test_qualified_builder_verdicts_are_reported_separately(tmp_path: Path) -> None:
    run = tmp_path / "control-trial-01"
    build_run_fixture(run, "task-1", sub_model="sub-y")

    task = summarize_run(run, parent_model="model-x")["tasks"][0]

    assert task["qualified_builder_verdicts"] == {"unknown": 1}


def test_missing_router_cost_generates_evidence_error(tmp_path: Path) -> None:
    """Blocker 3: Missing Router cost (both journal and Replay None) must append evidence error."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Journal has None cost
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": None,
            "model_usage": "in=100,out=50",
        }
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    # Replay also has None cost
    (replays / "task-1.jsonl").write_text(
        json.dumps({"request_id": "r1", "selected_model": "model-a", "cost_usd": None})
        + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # Must have evidence error about missing Router cost
    assert len(task["evidence_errors"]) > 0
    assert any("Router cost missing" in err for err in task["evidence_errors"])
    assert task["cost_complete"] is False


def test_negative_token_values_rejected_by_parse_model_usage(tmp_path: Path) -> None:
    """Blocker 4: parse_model_usage must reject negative token values."""
    run = tmp_path / "control-trial-01"
    run.mkdir()

    results = run / "results"
    results.mkdir()
    result = {
        "instance_id": "task-1",
        "status": "done",
        "seconds": 10,
        "session_ids": ["s"],
    }
    (results / "task-1.json").write_text(json.dumps(result))

    (run / "judge-results.jsonl").write_text(
        json.dumps({"instance_id": "task-1", "correct": True}) + "\n"
    )

    requests = run / "requests"
    requests.mkdir()
    # Journal has negative tokens
    rows = [
        {
            "task": "task-1",
            "request_id": "r1",
            "agent": "main",
            "agent_type": "main",
            "selected_model": "model-a",
            "cost_usd": 0.01,
            "model_usage": "in=-100,out=50",
        }
    ]
    (requests / "task-1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )

    replays = run / "replays"
    replays.mkdir()
    (replays / "task-1.jsonl").write_text(
        json.dumps({"request_id": "r1", "selected_model": "model-a", "cost_usd": 0.01})
        + "\n"
    )

    transcripts = run / "transcripts"
    transcripts.mkdir()
    (transcripts / "task-1").mkdir()
    parent = [
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": "s",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
            },
        }
    ]
    (transcripts / "task-1" / "s.jsonl").write_text(
        "\n".join(json.dumps(r) for r in parent) + "\n"
    )
    manifest = {
        "sessions": [
            {
                "instance_id": "task-1",
                "session_id": "s",
                "status": "complete",
                "files": ["s.jsonl"],
            }
        ]
    }
    (transcripts / "manifest.json").write_text(json.dumps(manifest, indent=2))

    summary = summarize_run(run, parent_model="model-a")
    task = summary["tasks"][0]

    # Must reject negative tokens and mark list_price incomplete
    assert task["cost_complete"] is False


@pytest.mark.parametrize("override_parent", [True, False])
def test_analyzer_cli_uses_plan_metadata_for_complete_pair_set(
    tmp_path: Path,
    override_parent: bool,
) -> None:
    """A study plan must supply the expected pair set and safe scenario metadata."""
    control = tmp_path / "control-trial-01"
    treatment = tmp_path / "treatment-trial-01"
    build_run_fixture(
        control,
        "task-1",
        sub_model="control-subagent",
    )
    build_run_fixture(
        treatment,
        "task-1",
        sub_model="cheap-subagent",
    )
    plan = {
        "schema": SCHEMA,
        "tasks": ["task-1"],
        "trials": 1,
        "seed": 5362,
        "parent_model": "parent-model",
        "cheap_model": "cheap-subagent",
        "control_target_hash": "control-hash",
        "treatment_target_hash": "treatment-hash",
    }
    plan_path = tmp_path / "study-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    output = tmp_path / "comparison.json"
    parent_args = ["--parent-model", "model-x"] if override_parent else []

    result = main(
        [
            "--control-dir",
            str(control),
            "--treatment-dir",
            str(treatment),
            "--output",
            str(output),
            "--plan",
            str(plan_path),
            *parent_args,
            "--control-subagent-model",
            "control-subagent",
            "--treatment-subagent-model",
            "cheap-subagent",
        ]
    )

    assert result == 0
    output_text = output.read_text(encoding="utf-8")
    assert output_text.endswith("\n")
    comparison = json.loads(output_text)
    assert comparison["recommendation"]["planned_pairs_complete"] is override_parent
    assert comparison["scenario"]["seed"] == plan["seed"]
    assert comparison["scenario"]["planned_pair_count"] == 1
    assert comparison["scenario"]["control_target_hash"] == "control-hash"
    if override_parent:
        assert comparison["paired_tasks"][0]["control_qualified_builder_verdicts"] == {
            "unknown": 1
        }
