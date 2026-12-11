"""Tests for agentic transcript correlation analysis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from recipe_lab.eval.agentic_transcript import (
    analyze_parent_transcript,
    is_read_only_shell,
)

PROMPT = "Inspect the repository and report the routing entry points."
CHILD_ANSWER = "The routing entry point is router.ts."


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    """Write JSONL records to path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_python_compile_is_not_read_only_verification() -> None:
    """py_compile writes bytecode files and is therefore not read-only."""
    command = (
        "python -I -m py_compile src/_pytest/logging.py "
        "testing/logging/test_fixture.py && echo OK && git diff --stat"
    )

    assert not is_read_only_shell(command)


def test_python_expression_check_is_read_only_verification() -> None:
    command = (
        'python3 -c "import xarray as xr; '
        "print(xr.merge([xr.Dataset({'a': 0})]))\" 2>&1 | tail -5"
    )

    assert is_read_only_shell(command)


def test_dev_null_stderr_suppression_is_read_only_verification() -> None:
    command = (
        'grep -n "def set_level" src/_pytest/logging.py | head -5; '
        'python -c "import sys; print(sys.version)" 2>/dev/null'
    )

    assert is_read_only_shell(command)


def test_python_file_mutation_is_not_read_only_verification() -> None:
    command = "python3 -c \"open('result.txt', 'w').write('changed')\""

    assert not is_read_only_shell(command)


def test_sed_backup_suffix_is_not_read_only_verification() -> None:
    command = "sed -i.bak 's/old/new/' src/router.py"

    assert not is_read_only_shell(command)


def test_append_redirection_is_not_read_only_verification() -> None:
    command = "echo changed >> result.txt"

    assert not is_read_only_shell(command)


def test_sed_write_command_is_not_read_only_verification() -> None:
    command = "sed '1w result.txt' src/router.py"

    assert not is_read_only_shell(command)


def test_aliased_builtin_open_is_not_read_only_verification() -> None:
    command = "python3 -c \"import builtins as b; b.open('result.txt', 'w')\""

    assert not is_read_only_shell(command)


def test_newline_separated_mutation_is_not_hidden_by_read_command() -> None:
    command = "git diff\nrm result.txt"

    assert not is_read_only_shell(command)


def assistant_tool(
    tool_use_id: str, name: str, tool_input: dict[str, Any]
) -> dict[str, Any]:
    """Create an assistant message with a tool use."""
    return {
        "type": "assistant",
        "uuid": f"assistant-{tool_use_id}",
        "sessionId": "session",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": name,
                    "input": tool_input,
                }
            ],
        },
    }


def assistant_text(text: str) -> dict[str, Any]:
    """Create an assistant message with text content."""
    return {
        "type": "assistant",
        "sessionId": "session",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
    }


def user_text(text: str) -> dict[str, Any]:
    """Create a user message with text content."""
    return {
        "type": "user",
        "promptId": "prompt",
        "message": {"role": "user", "content": text},
    }


def tool_result(
    tool_use_id: str,
    *,
    agent_id: str | None = None,
    prompt: str | None = None,
    content: str | None = None,
    agent_type: str | None = "Explore",
) -> dict[str, Any]:
    """Create a tool result message."""
    record: dict[str, Any] = {
        "type": "user",
        "promptId": "prompt",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": "ok",
                }
            ],
        },
    }
    if agent_id is not None:
        record["toolUseResult"] = {
            "agentId": agent_id,
            "status": "completed",
            "content": [{"type": "text", "text": content or ""}],
            "prompt": prompt or "",
            "totalToolUseCount": 1,
        }
        if agent_type is not None:
            record["toolUseResult"]["agentType"] = agent_type
    return record


def child_records(
    agent_id: str,
    *,
    prompt: str = PROMPT,
    answer: str = CHILD_ANSWER,
    tool_name: str | None = None,
    tool_input: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Create child transcript records."""
    records: list[dict[str, Any]] = [
        {
            "type": "user",
            "agentId": agent_id,
            "sessionId": "session",
            "message": {"role": "user", "content": prompt},
        }
    ]
    if tool_name is not None:
        record = assistant_tool("child-tool", tool_name, tool_input or {})
        record["agentId"] = agent_id
        record["sessionId"] = "session"
        records.append(record)
    final = assistant_text(answer)
    final["agentId"] = agent_id
    final["sessionId"] = "session"
    records.append(final)
    return records


def test_exact_agent_join_uses_tool_id_agent_id_sessions_prompt_and_final_hash(
    tmp_path: Path,
) -> None:
    """Test exact correlation with matching tool_use_id, agent_id, session, prompt and final text."""
    agent_id = "abc123"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
            ),
            assistant_text("Parent answer using the child result."),
            user_text("Now use that information to make a different change."),
        ],
    )
    write_jsonl(children / f"agent-{agent_id}.jsonl", child_records(agent_id))

    result = analyze_parent_transcript(parent)

    assert result["schema"] == "recipe-lab-agentic-transcript-v1"
    assert "parent_sha256" in result
    assert len(result["delegations"]) == 1

    delegation = result["delegations"][0]
    assert delegation["tool_use_id"] == "call-1"
    assert delegation["agent_id"] == agent_id
    assert delegation["agent_type"] == "Explore"
    assert delegation["correlation"] == "exact"
    assert delegation["verdict"] == "kept"
    assert delegation["parent_answered"]
    assert delegation["window_ended_by_human_prompt"]

    # Must not contain prompt or answer text
    result_str = json.dumps(result)
    assert PROMPT not in result_str
    assert CHILD_ANSWER not in result_str


def test_exact_join_ignores_crlf_in_returned_result(tmp_path: Path) -> None:
    """Claude Code can return the child answer with CRLF line endings."""
    agent_id = "abc123"
    answer = "First line.\nSecond line.\n"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=answer.replace("\n", "\r\n"),
            ),
            assistant_text("Parent answer using the child result."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl", child_records(agent_id, answer=answer)
    )

    delegation = analyze_parent_transcript(parent)["delegations"][0]

    assert delegation["correlation"] == "exact"


def test_exact_join_ignores_html_escaping_in_returned_result(tmp_path: Path) -> None:
    """Task notifications escape angle brackets in the returned answer."""
    agent_id = "abc123"
    answer = "The type is list[str] -> tuple[str, int]."
    returned = answer.replace("<", "&lt;").replace(">", "&gt;")
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=returned,
            ),
            assistant_text("Parent answer using the child result."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl", child_records(agent_id, answer=answer)
    )

    delegation = analyze_parent_transcript(parent)["delegations"][0]

    assert delegation["correlation"] == "exact"


def test_agent_type_falls_back_to_spawn_input_for_async_result(tmp_path: Path) -> None:
    """Test async Agent results using the spawn input when agentType is absent."""
    agent_id = "abc123"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type=None,
            ),
            assistant_text("Parent answer using the child result."),
        ],
    )
    write_jsonl(children / f"agent-{agent_id}.jsonl", child_records(agent_id))

    result = analyze_parent_transcript(parent)

    assert result["delegations"][0]["agent_type"] == "general-purpose"


@pytest.mark.parametrize(
    ("queued", "completed"), [(False, True), (True, True), (True, False)]
)
def test_async_task_notification_supplies_completion_result(
    tmp_path: Path, queued: bool, completed: bool
) -> None:
    """Test exact correlation from the completion notification after async launch."""
    agent_id = "abc123"
    tool_use_id = "call-1"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"
    launch = tool_result(
        tool_use_id,
        agent_id=agent_id,
        prompt=PROMPT,
        content="",
        agent_type=None,
    )
    launch["toolUseResult"]["status"] = "async_launched"
    status = "completed" if completed else "failed"
    answer = CHILD_ANSWER if completed else ""
    notification = user_text(
        "<task-notification>\n"
        f"<task-id>{agent_id}</task-id>\n"
        f"<tool-use-id>{tool_use_id}</tool-use-id>\n"
        f"<status>{status}</status>\n"
        f"<result>{answer}</result>\n"
        "</task-notification>"
    )
    notification["origin"] = {"kind": "task-notification"}
    notifications = [notification]
    if queued:
        notifications.insert(
            0,
            {
                "type": "attachment",
                "attachment": {
                    "type": "queued_command",
                    "origin": notification["origin"],
                    "prompt": notification["message"]["content"],
                },
            },
        )

    write_jsonl(
        parent,
        [
            assistant_tool(
                tool_use_id,
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            launch,
            *notifications,
            assistant_tool("parent-read", "Read", {"file_path": "routing.py"}),
            assistant_text("Parent answer using the child result."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            answer=answer,
            tool_name="Read",
            tool_input={"file_path": "routing.py"},
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["agent_type"] == "general-purpose"
    assert delegation["correlation"] == ("exact" if completed else "ambiguous")
    assert delegation["verdict"] == ("verified" if completed else "unknown")


def test_automatic_sidechain_without_parent_agent_call_is_ignored(
    tmp_path: Path,
) -> None:
    """Test that child files without corresponding parent spawn are ignored."""
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(parent, [assistant_text("No delegation here.")])
    write_jsonl(children / "agent-sidechain.jsonl", child_records("sidechain"))

    result = analyze_parent_transcript(parent)

    assert len(result["delegations"]) == 0


def test_missing_child_is_unknown(tmp_path: Path) -> None:
    """Test that missing child transcript results in unknown verdict."""
    parent = tmp_path / "session.jsonl"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id="missing",
                prompt=PROMPT,
                content=CHILD_ANSWER,
            ),
        ],
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["correlation"] == "missing-child"
    assert delegation["verdict"] == "unknown"


def test_prompt_mismatch_is_ambiguous_and_unknown(tmp_path: Path) -> None:
    """Test that prompt mismatch results in ambiguous correlation and unknown verdict."""
    agent_id = "abc123"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
            ),
            assistant_text("Done."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(agent_id, prompt="A different prompt"),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["correlation"] == "ambiguous"
    assert delegation["verdict"] == "unknown"


def test_truncated_parent_window_is_unknown(tmp_path: Path) -> None:
    """Test that truncated parent window (no answer, no human prompt) results in unknown."""
    agent_id = "abc123"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
            ),
        ],
    )
    write_jsonl(children / f"agent-{agent_id}.jsonl", child_records(agent_id))

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "unknown"
    assert not delegation["parent_answered"]
    assert not delegation["window_ended_by_human_prompt"]


@pytest.mark.parametrize("write_failed", [False, True])
def test_parent_rework_requires_an_effective_edit(
    tmp_path: Path, write_failed: bool
) -> None:
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool(
                "call-2",
                "Edit",
                {
                    "file_path": file_path,
                    "old_string": "old",
                    "new_string": "new",
                },
            ),
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "call-2",
                            "is_error": write_failed,
                        }
                    ]
                },
            },
            assistant_text("Done."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={
                "file_path": file_path,
                "old_string": "old",
                "new_string": "new",
            },
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == ("kept" if write_failed else "reworked")
    assert [op["path"] for op in delegation["evidence"]] == (
        [] if write_failed else [file_path]
    )


def test_parent_read_of_child_file_is_verified(tmp_path: Path) -> None:
    """Test that parent reading child-touched file is classified as verified."""
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool("call-2", "Read", {"file_path": file_path}),
            assistant_text("Verified the change."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={
                "file_path": file_path,
                "old_string": "old",
                "new_string": "new",
            },
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "verified"


def test_parent_answer_without_touching_child_files_is_kept(tmp_path: Path) -> None:
    """Test that parent answering without touching child files is classified as kept."""
    agent_id = "abc123"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "Explore",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
            ),
            assistant_text("Parent answer using the child result."),
            user_text("Now use that information."),
        ],
    )
    write_jsonl(children / f"agent-{agent_id}.jsonl", child_records(agent_id))

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "kept"


def test_general_purpose_child_reports_write_calls(tmp_path: Path) -> None:
    """A builder child exposes write evidence without exposing its prompt."""
    agent_id = "builder-write"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"
    file_path = "/repo/src/router.ts"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_text("Done."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Write",
            tool_input={"file_path": file_path, "content": "fixed"},
        ),
    )

    delegation = analyze_parent_transcript(parent)["delegations"][0]

    assert delegation["agent_type"] == "general-purpose"
    assert delegation["child_write_tool_calls"] == 1
    assert delegation["child_write_paths"] == [file_path]
    assert delegation["child_read_tool_calls"] == 0
    assert delegation["child_shell_tool_calls"] == 0


def test_read_only_child_reports_zero_write_calls(tmp_path: Path) -> None:
    """A read-only child is not misreported as a builder."""
    agent_id = "builder-read"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Inspect routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_text("Done."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Read",
            tool_input={"file_path": "/repo/src/router.ts"},
        ),
    )

    delegation = analyze_parent_transcript(parent)["delegations"][0]

    assert delegation["child_write_tool_calls"] == 0
    assert delegation["child_read_tool_calls"] == 1
    assert delegation["child_shell_tool_calls"] == 0


def test_builder_fields_do_not_expose_prompt_or_answer_text(tmp_path: Path) -> None:
    """Builder counters remain metadata-only."""
    agent_id = "builder-private"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_text("Done."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={
                "file_path": "/repo/src/router.ts",
                "old_string": "old",
                "new_string": "new",
            },
        ),
    )

    result = analyze_parent_transcript(parent)

    assert result["delegations"][0]["child_write_tool_calls"] == 1
    serialized = json.dumps(result)
    assert PROMPT not in serialized
    assert CHILD_ANSWER not in serialized


def test_new_human_prompt_ends_the_parent_window(tmp_path: Path) -> None:
    """Test that new human prompt ends the parent evaluation window."""
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_text("Done."),
            user_text("Actually, change a different file too."),
            assistant_tool("call-2", "Edit", {"file_path": file_path}),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={"file_path": file_path},
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "kept"
    assert delegation["window_ended_by_human_prompt"]


def test_unstructured_bash_mutation_is_unknown(tmp_path: Path) -> None:
    """Test that unstructured bash commands are conservatively marked unknown."""
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool(
                "call-2",
                "Bash",
                {"command": f"sed -i 's/old/new/' {file_path}"},
            ),
            assistant_text("Modified via shell."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={"file_path": file_path},
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "unknown"


def test_read_only_bash_inspection_verifies_child_change(tmp_path: Path) -> None:
    """Test that a parent's read-only shell check counts as verification."""
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool(
                "call-2",
                "Bash",
                {"command": "git status --short && git diff -- src/router.ts"},
            ),
            assistant_text("Checked the child's change."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={"file_path": file_path},
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "verified"
    assert delegation["evidence"] == [
        {"kind": "shell-verify", "path": "", "tool": "Bash"}
    ]


def test_read_only_file_inspection_after_git_diff_verifies_child_change(
    tmp_path: Path,
) -> None:
    """A parent may combine diff and file inspection in one read-only command."""
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool(
                "call-2",
                "Bash",
                {"command": "git diff && sed -n 70,100p src/router.ts"},
            ),
            assistant_text("Checked the child's change."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={"file_path": file_path},
        ),
    )

    delegation = analyze_parent_transcript(parent)["delegations"][0]

    assert delegation["verdict"] == "verified"
    assert delegation["evidence"] == [
        {"kind": "shell-verify", "path": "", "tool": "Bash"}
    ]


def test_read_only_pipeline_inspection_verifies_child_change(tmp_path: Path) -> None:
    """A pipeline of read-only file inspectors is verification, not mutation."""
    agent_id = "abc123"
    file_path = "/repo/src/router.ts"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool(
                "call-2",
                "Bash",
                {
                    "command": (
                        'grep -n "router" -r src/ | head -40; '
                        "echo ---; sed -n 1,20p src/router.ts"
                    )
                },
            ),
            assistant_text("Checked the child's change."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={"file_path": file_path},
        ),
    )

    delegation = analyze_parent_transcript(parent)["delegations"][0]

    assert delegation["verdict"] == "verified"
    assert delegation["evidence"] == [
        {"kind": "shell-verify", "path": "", "tool": "Bash"}
    ]


def test_unrelated_parent_write_is_unknown(tmp_path: Path) -> None:
    """Test that parent writes to unrelated files are marked unknown."""
    agent_id = "abc123"
    parent = tmp_path / "session.jsonl"
    children = tmp_path / "session" / "subagents"

    write_jsonl(
        parent,
        [
            assistant_tool(
                "call-1",
                "Agent",
                {
                    "description": "Fix routing",
                    "prompt": PROMPT,
                    "subagent_type": "general-purpose",
                },
            ),
            tool_result(
                "call-1",
                agent_id=agent_id,
                prompt=PROMPT,
                content=CHILD_ANSWER,
                agent_type="general-purpose",
            ),
            assistant_tool(
                "call-2",
                "Edit",
                {
                    "file_path": "/repo/unrelated.ts",
                    "old_string": "foo",
                    "new_string": "bar",
                },
            ),
            assistant_text("Modified something else."),
        ],
    )
    write_jsonl(
        children / f"agent-{agent_id}.jsonl",
        child_records(
            agent_id,
            tool_name="Edit",
            tool_input={
                "file_path": "/repo/src/router.ts",
                "old_string": "old",
                "new_string": "new",
            },
        ),
    )

    result = analyze_parent_transcript(parent)

    delegation = result["delegations"][0]
    assert delegation["verdict"] == "unknown"


def test_malformed_jsonl_is_skipped(tmp_path: Path) -> None:
    """Test that malformed JSONL lines are skipped gracefully."""
    parent = tmp_path / "session.jsonl"

    parent.write_text(
        "not json\n"
        + json.dumps(assistant_text("Still readable."), ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )

    result = analyze_parent_transcript(parent)

    assert len(result["delegations"]) == 0


def test_missing_session_id_prevents_exact_correlation(tmp_path):
    """When either parent or child lacks session_id, correlation is ambiguous, not exact."""
    # Case 1: Parent has session, child missing session
    agent_id = "agent-no-child-session"
    parent = tmp_path / "session1.jsonl"
    children = tmp_path / "session1" / "subagents"
    children.mkdir(parents=True)

    write_jsonl(
        parent,
        [
            assistant_tool("call-1", "Agent", {"prompt": "do X"}),
            tool_result("call-1", agent_id=agent_id, prompt="do X", content="done"),
        ],
    )

    # Child without sessionId field
    with open(children / f"agent-{agent_id}.jsonl", "w") as f:
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "agentId": agent_id,
                    "message": {"role": "user", "content": "do X"},
                }
            )
            + "\n"
        )
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "agentId": agent_id,
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "done"}],
                    },
                }
            )
            + "\n"
        )

    result = analyze_parent_transcript(parent)
    assert result["schema"] == "recipe-lab-agentic-transcript-v1"
    assert len(result["delegations"]) == 1
    deleg = result["delegations"][0]
    assert (
        deleg["correlation"] == "ambiguous"
    ), "Missing child session should prevent exact correlation"
    assert deleg["verdict"] == "unknown"

    # Case 2: Parent missing session, child has session
    agent_id2 = "agent-no-parent-session"
    parent2 = tmp_path / "session2.jsonl"
    children2 = tmp_path / "session2" / "subagents"
    children2.mkdir(parents=True)

    # Parent without sessionId
    with open(parent2, "w") as f:
        # Assistant tool call without sessionId
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "uuid": "assistant-call-2",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call-2",
                                "name": "Agent",
                                "input": {"prompt": "do Y"},
                            }
                        ],
                    },
                }
            )
            + "\n"
        )
        # Tool result with agentId
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "promptId": "prompt",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "call-2",
                                "content": "ok",
                            }
                        ],
                    },
                    "toolUseResult": {
                        "agentId": agent_id2,
                        "agentType": "Explore",
                        "status": "completed",
                        "content": [{"type": "text", "text": "finished"}],
                        "prompt": "do Y",
                        "totalToolUseCount": 1,
                    },
                }
            )
            + "\n"
        )

    with open(children2 / f"agent-{agent_id2}.jsonl", "w") as f:
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "agentId": agent_id2,
                    "sessionId": "child-session",
                    "message": {"role": "user", "content": "do Y"},
                }
            )
            + "\n"
        )
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "agentId": agent_id2,
                    "sessionId": "child-session",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "finished"}],
                    },
                }
            )
            + "\n"
        )

    result2 = analyze_parent_transcript(parent2)
    assert len(result2["delegations"]) == 1
    deleg2 = result2["delegations"][0]
    assert (
        deleg2["correlation"] == "ambiguous"
    ), "Missing parent session should prevent exact correlation"
    assert deleg2["verdict"] == "unknown"
