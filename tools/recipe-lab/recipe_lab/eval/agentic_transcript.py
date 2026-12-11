"""Analyze delegated subagent transcripts for correlation and rework classification.

This module matches parent Agent/Task calls to child transcripts using deterministic
joins (tool_use_id, agent_id, session_id, prompt text, final text hash). It then
classifies parent behavior after the tool result:

- reworked: parent writes to files the child wrote
- verified: parent reads files the child touched
- kept: parent answers without touching child files
- unknown: ambiguous correlation, truncated window, or unstructured parent mutation

Privacy: prompts and answers never leave this analyzer; only metadata and hashes
are emitted.
"""

from __future__ import annotations

import ast
import hashlib
import html
import json
import shlex
from pathlib import Path
from typing import Any

SCHEMA = "recipe-lab-agentic-transcript-v1"
AGENT_TOOLS = {"Agent", "Task"}
WRITE_TOOLS = {"Edit", "MultiEdit", "NotebookEdit", "Write"}
READ_TOOLS = {"Read"}
SHELL_TOOLS = {"Bash", "Shell", "Command"}
READ_ONLY_GIT_SUBCOMMANDS = {
    "diff",
    "log",
    "ls-files",
    "rev-parse",
    "show",
    "status",
}
READ_ONLY_FILE_COMMANDS = {
    "cat",
    "echo",
    "grep",
    "head",
    "ls",
    "printf",
    "pwd",
    "tail",
    "wc",
}
PYTHON_EXECUTABLES = {"python", "python3"}
PYTHON_OPTION_FLAGS = {"-B", "-E", "-I", "-s", "-S", "-u"}
DISALLOWED_PYTHON_IMPORTS = {
    "os",
    "pathlib",
    "shutil",
    "socket",
    "subprocess",
    "tempfile",
}
DISALLOWED_PYTHON_CALLS = {"__import__", "compile", "eval", "exec"}
DISALLOWED_PYTHON_ATTRIBUTES = {
    "check_call",
    "check_output",
    "chmod",
    "execv",
    "fork",
    "kill",
    "mkdir",
    "open",
    "popen",
    "remove",
    "rename",
    "replace",
    "rmdir",
    "run",
    "spawn",
    "system",
    "unlink",
    "write",
    "write_bytes",
    "write_text",
}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read JSONL records from path, skipping malformed lines."""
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


def content_blocks(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract content blocks from a message record."""
    content = record.get("message", {}).get("content")
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def text_content(value: Any) -> str:
    """Extract text from content value (string or block list)."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            block.get("text", "")
            for block in value
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return ""


def first_user_text(records: list[dict[str, Any]]) -> str:
    """Find the first non-tool-result user text in records."""
    for record in records:
        if record.get("type") != "user":
            continue
        if record.get("toolUseResult") is not None:
            continue
        content = record.get("message", {}).get("content")
        if isinstance(content, str):
            return content
        blocks = content_blocks(record)
        if blocks and all(block.get("type") != "tool_result" for block in blocks):
            text = text_content(blocks)
            if text:
                return text
    return ""


def final_assistant_text(records: list[dict[str, Any]]) -> str:
    """Find the last assistant text message in records."""
    final = ""
    for record in records:
        if record.get("type") != "assistant":
            continue
        text = "".join(
            block.get("text", "")
            for block in content_blocks(record)
            if block.get("type") == "text"
        )
        if text:
            final = text
    return final


def result_text(result: dict[str, Any]) -> str:
    """Extract text from tool result content."""
    return text_content(result.get("content"))


def extract_tag(text: str, tag: str) -> str | None:
    """Extract the first XML-like tag value from text."""
    start_tag = f"<{tag}>"
    end_tag = f"</{tag}>"
    start = text.find(start_tag)
    if start < 0:
        return None
    start += len(start_tag)
    end = text.find(end_tag, start)
    if end < 0:
        return None
    return text[start:end]


def digest(text: str) -> str:
    """Return SHA256 hash of text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_transcript_text(text: str) -> str:
    """Normalize text changes introduced by Claude Code transcript transports."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return html.unescape(normalized)


def is_human_prompt(record: dict[str, Any]) -> bool:
    """Check if record is a human user prompt (not tool result)."""
    if record.get("type") != "user" or record.get("isMeta"):
        return False
    origin = record.get("origin")
    if isinstance(origin, dict) and origin.get("kind") == "task-notification":
        return False
    if record.get("toolUseResult") is not None or record.get("sourceToolUseID"):
        return False
    if record.get("message", {}).get("role") != "user":
        return False
    content = record.get("message", {}).get("content")
    if isinstance(content, str):
        return bool(content.strip())
    blocks = content_blocks(record)
    return bool(blocks) and all(block.get("type") != "tool_result" for block in blocks)


def is_read_only_python_source(source: str) -> bool:
    """Recognize Python snippets that only inspect or compute verification data."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False

    for node in ast.walk(tree):
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            return False
        if isinstance(node, ast.Import) and any(
            alias.name.split(".", 1)[0] in DISALLOWED_PYTHON_IMPORTS
            for alias in node.names
        ):
            return False
        if (
            isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".", 1)[0] in DISALLOWED_PYTHON_IMPORTS
        ):
            return False
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            if node.func.id in DISALLOWED_PYTHON_CALLS:
                return False
            if node.func.id == "open":
                mode = node.args[1] if len(node.args) > 1 else None
                if mode is not None:
                    if not isinstance(mode, ast.Constant) or not isinstance(
                        mode.value, str
                    ):
                        return False
                    if set(mode.value) - set("rbtU"):
                        return False
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in DISALLOWED_PYTHON_ATTRIBUTES
        ):
            return False
    return True


def is_read_only_python(tokens: list[str]) -> bool:
    """Recognize standard Python verification invocations."""
    args = tokens[1:]
    index = 0
    while index < len(args) and args[index] in PYTHON_OPTION_FLAGS:
        index += 1
    if index >= len(args):
        return False
    if args[index] == "-c" and len(args) > index + 1:
        return is_read_only_python_source(args[index + 1])
    return False


def is_read_only_shell(command: str) -> bool:
    """Recognize conservative read-only inspection pipelines."""
    if not command or any(token in command for token in ("$(", "${", "`")):
        return False

    normalized = command.replace("2>&1", "").replace("2>/dev/null", "")
    lexer = shlex.shlex(normalized, posix=True, punctuation_chars=";&|<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        shell_tokens = list(lexer)
    except ValueError:
        return False

    segments: list[list[str]] = []
    current: list[str] = []
    for token in shell_tokens:
        if token in {";", "\n", "&&", "||", "|"}:
            if not current:
                return False
            segments.append(current)
            current = []
            continue
        if any(char in token for char in "&<>"):
            return False
        current.append(token)
    if current:
        segments.append(current)
    if not segments:
        return False

    for tokens in segments:
        if not tokens:
            return False
        if tokens[0] in PYTHON_EXECUTABLES:
            if not is_read_only_python(tokens):
                return False
            continue
        if tokens[0] in READ_ONLY_FILE_COMMANDS:
            continue
        if tokens[0] == "sed":
            if any(
                token == "--in-place"
                or token.startswith("--in-place=")
                or token in {"-f", "--file"}
                or token.startswith("-f")
                or "w" in token
                or "W" in token
                or (
                    token.startswith("-")
                    and not token.startswith("--")
                    and "i" in token[1:]
                )
                for token in tokens[1:]
            ):
                return False
            continue
        if tokens[0] != "git":
            return False

        index = 1
        while index < len(tokens):
            token = tokens[index]
            if token in {"-C", "-c"}:
                index += 2
                continue
            if token == "--no-pager":
                index += 1
                continue
            break
        if index >= len(tokens) or tokens[index] not in READ_ONLY_GIT_SUBCOMMANDS:
            return False
        if any(token.startswith("--output") for token in tokens[index + 1 :]):
            return False
    return True


def file_operation(block: dict[str, Any]) -> dict[str, str] | None:
    """Extract file operation (read/write) from tool use block."""
    if block.get("type") != "tool_use":
        return None
    name = block.get("name")
    tool_input = block.get("input")
    if name in SHELL_TOOLS:
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        kind = (
            "shell-verify"
            if isinstance(command, str) and is_read_only_shell(command)
            else "shell"
        )
        return {"kind": kind, "path": "", "tool": str(name)}
    if name not in WRITE_TOOLS | READ_TOOLS or not isinstance(tool_input, dict):
        return None
    path = (
        tool_input.get("file_path")
        or tool_input.get("path")
        or tool_input.get("notebook_path")
    )
    if not isinstance(path, str) or not path:
        return None
    return {
        "kind": "write" if name in WRITE_TOOLS else "read",
        "path": path,
        "tool": str(name),
    }


def file_operations(records: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract all file operations from records."""
    blocks = [block for record in records for block in content_blocks(record)]
    failed = {
        block["tool_use_id"]
        for block in blocks
        if block.get("type") == "tool_result"
        and block.get("is_error")
        and isinstance(block.get("tool_use_id"), str)
    }
    return [
        operation
        for block in blocks
        if (operation := file_operation(block)) is not None
        and (operation["kind"] != "write" or block.get("id") not in failed)
    ]


def collect_after_result(
    records: list[dict[str, Any]], result_index: int
) -> tuple[list[dict[str, str]], int | None, bool]:
    """Collect parent operations after tool result until human prompt boundary."""
    boundary: int | None = None
    parent_answer = False
    for index in range(result_index + 1, len(records)):
        record = records[index]
        if is_human_prompt(record):
            boundary = index
            break
        if record.get("type") == "assistant" and final_assistant_text([record]):
            parent_answer = True
    return (
        file_operations(records[result_index + 1 : boundary]),
        boundary,
        parent_answer,
    )


def find_result(
    records: list[dict[str, Any]], tool_use_id: str
) -> tuple[int, dict[str, Any]] | None:
    """Find tool result with matching tool_use_id and agent metadata."""
    for index, record in enumerate(records):
        if record.get("type") != "user":
            continue
        result = record.get("toolUseResult")
        if not isinstance(result, dict) or not result.get("agentId"):
            continue
        if any(
            block.get("type") == "tool_result"
            and block.get("tool_use_id") == tool_use_id
            for block in content_blocks(record)
        ):
            agent_id = result.get("agentId")
            for later_index in range(index + 1, len(records)):
                notification = records[later_index]
                origin = notification.get("origin")
                content = notification.get("message", {}).get("content")
                attachment = notification.get("attachment")
                if (
                    isinstance(attachment, dict)
                    and attachment.get("type") == "queued_command"
                ):
                    origin = attachment.get("origin")
                    content = attachment.get("prompt")
                if (
                    not isinstance(origin, dict)
                    or origin.get("kind") != "task-notification"
                    or not isinstance(content, str)
                    or extract_tag(content, "task-id") != agent_id
                    or extract_tag(content, "tool-use-id") != tool_use_id
                    or extract_tag(content, "status") != "completed"
                ):
                    continue
                completed_result = dict(result)
                completed_result["content"] = [
                    {
                        "type": "text",
                        "text": extract_tag(content, "result") or "",
                    }
                ]
                return later_index, completed_result
            return index, result
    return None


def child_path(parent: Path, agent_id: str) -> Path:
    """Return expected child transcript path."""
    return parent.parent / parent.stem / "subagents" / f"agent-{agent_id}.jsonl"


def classify(
    child_ops: list[dict[str, str]],
    parent_ops: list[dict[str, str]],
) -> tuple[str, list[dict[str, str]]]:
    """Classify parent behavior relative to child operations."""
    # Shell commands are conservative unknowns
    if any(op["kind"] == "shell" for op in parent_ops):
        return "unknown", [op for op in parent_ops if op["kind"] == "shell"]

    child_writes = {
        operation["path"] for operation in child_ops if operation["kind"] == "write"
    }
    parent_writes = [
        operation for operation in parent_ops if operation["kind"] == "write"
    ]
    same_writes = [
        operation for operation in parent_writes if operation["path"] in child_writes
    ]
    if same_writes:
        return "reworked", same_writes

    child_paths = {operation["path"] for operation in child_ops}
    parent_reads = [
        operation
        for operation in parent_ops
        if operation["kind"] == "read" and operation["path"] in child_paths
    ]
    if parent_reads:
        return "verified", parent_reads
    shell_checks = [
        operation for operation in parent_ops if operation["kind"] == "shell-verify"
    ]
    if shell_checks:
        return "verified", shell_checks

    # Unrelated parent writes are unknown
    if parent_writes:
        return "unknown", parent_writes
    return "kept", []


def analyze_parent_transcript(parent: Path) -> dict[str, Any]:
    """Analyze parent transcript for subagent delegations and rework classification.

    Returns:
        Dictionary with schema, parent_sha256, and delegations list.
        Each delegation contains tool_use_id, agent_id, agent_type, correlation,
        verdict, evidence, child_tool_counts, child read/write/shell counts,
        parent_answered, and window_ended_by_human_prompt.
    """
    parent_records = read_jsonl(parent)
    parent_sha256 = digest(parent.read_text(encoding="utf-8"))
    delegations: list[dict[str, Any]] = []

    for spawn in parent_records:
        if spawn.get("type") != "assistant":
            continue
        for block in content_blocks(spawn):
            if block.get("type") != "tool_use" or block.get("name") not in AGENT_TOOLS:
                continue
            tool_use_id = block.get("id")
            tool_input = block.get("input")
            if not isinstance(tool_use_id, str) or not isinstance(tool_input, dict):
                continue
            matched = find_result(parent_records, tool_use_id)
            if matched is None:
                continue
            result_index, result = matched
            agent_id = str(result["agentId"])
            path = child_path(parent, agent_id)
            spawn_prompt = tool_input.get("prompt")
            spawn_prompt = spawn_prompt if isinstance(spawn_prompt, str) else ""
            result_prompt = result.get("prompt")
            result_prompt = result_prompt if isinstance(result_prompt, str) else ""
            child = read_jsonl(path) if path.is_file() else []
            child_prompt = first_user_text(child)
            child_final = final_assistant_text(child)
            returned_text = result_text(result)

            prompt_matches = (
                bool(child)
                and child_prompt == spawn_prompt
                and result_prompt == spawn_prompt
            )
            final_text_matches = bool(child_final) and normalize_transcript_text(
                child_final
            ) == normalize_transcript_text(returned_text)
            child_sessions = {
                record["sessionId"]
                for record in child
                if isinstance(record.get("sessionId"), str)
            }
            parent_session = spawn.get("sessionId")
            # Exact correlation requires both sessions present and equal
            session_matches = isinstance(parent_session, str) and child_sessions == {
                parent_session
            }

            if not child:
                correlation = "missing-child"
            elif prompt_matches and final_text_matches and session_matches:
                correlation = "exact"
            else:
                correlation = "ambiguous"

            parent_ops, boundary, parent_answer = collect_after_result(
                parent_records, result_index
            )
            child_ops = file_operations(child)
            if correlation == "exact" and (parent_answer or boundary is not None):
                verdict, evidence = classify(child_ops, parent_ops)
            else:
                verdict, evidence = "unknown", []

            child_blocks = [item for record in child for item in content_blocks(record)]
            child_tool_counts = sum(
                item.get("type") == "tool_use" for item in child_blocks
            )
            successful_results = {
                item["tool_use_id"]
                for item in child_blocks
                if item.get("type") == "tool_result"
                and isinstance(item.get("tool_use_id"), str)
                and not item.get("is_error")
            }
            child_successful_write_paths = [
                operation["path"]
                for item in child_blocks
                if item.get("id") in successful_results
                and (operation := file_operation(item)) is not None
                and operation["kind"] == "write"
            ]

            delegations.append(
                {
                    "tool_use_id": tool_use_id,
                    "agent_id": agent_id,
                    "agent_type": result.get("agentType")
                    or tool_input.get("subagent_type"),
                    "session_id": parent_session,
                    "correlation": correlation,
                    "verdict": verdict,
                    "evidence": evidence,
                    "child_tool_counts": child_tool_counts,
                    "child_read_tool_calls": sum(
                        operation["kind"] == "read" for operation in child_ops
                    ),
                    "child_write_tool_calls": sum(
                        operation["kind"] == "write" for operation in child_ops
                    ),
                    "child_write_paths": [
                        operation["path"]
                        for operation in child_ops
                        if operation["kind"] == "write"
                    ],
                    "child_successful_write_paths": child_successful_write_paths,
                    "child_shell_tool_calls": sum(
                        operation["kind"] == "shell" for operation in child_ops
                    ),
                    "parent_answered": parent_answer,
                    "window_ended_by_human_prompt": boundary is not None,
                }
            )

    return {
        "schema": SCHEMA,
        "parent_sha256": parent_sha256,
        "delegations": delegations,
    }
