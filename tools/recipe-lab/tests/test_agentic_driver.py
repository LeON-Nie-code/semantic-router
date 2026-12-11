"""AG2 (Z14): the agentic driver and judge over a mock stack.

The mock stack is three fakes:

- an Anthropic mock backend (records every received header, replies a
  valid non-streaming message JSON);
- a fake `claude` executable (one main-agent request with the native
  W2 session header, one sub-agent request adding the agent header,
  then a CC-style result JSON and a real edit to the task's tracked file);
- a fake judge command (reads {predictions_path}, writes {report_path}
  with `resolved` = the patch is non-empty).

Through them the driver end-to-end contract is exercised without cloning
SWE-bench repos: per-task journals with injected request ids, the Z9
sub-agent manifest, sr-bench-shaped task rows, and the judge merge.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
from recipe_lab.cli import main
from recipe_lab.eval.swebench_judge import JudgeError, parse_report
from recipe_lab.run.agentic_driver import HeaderForwardProxy, task_result_rows

MOCK_MESSAGE = {
    "id": "msg_mock",
    "type": "message",
    "role": "assistant",
    "model": "mock-model",
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 3, "output_tokens": 2},
}

FAKE_CLAUDE = r'''
"""Fake headless claude: one main request, one sub-agent request, an edit."""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

base = os.environ["ANTHROPIC_BASE_URL"]
required_flags = [
    flag
    for flag in os.environ.get("FAKE_CLAUDE_REQUIRED_FLAGS", "").split(",")
    if flag
]
missing_flags = [flag for flag in required_flags if flag not in sys.argv]
if missing_flags:
    raise SystemExit("missing Claude flags: " + ", ".join(missing_flags))
session_id = "fake-session-" + Path.cwd().name
headers = {
    "content-type": "application/json",
    "anthropic-version": "2023-06-01",
    "x-api-key": os.environ.get("ANTHROPIC_API_KEY", "dummy"),
    "x-claude-code-session-id": session_id,
}
body = json.dumps({
    "model": "mock-model",
    "max_tokens": 32,
    "messages": [{"role": "user", "content": "fix the bug"}],
}).encode()
for extra in ({}, {"x-claude-code-agent-id": "fake-agent-1"}):
    request = urllib.request.Request(
        base + "/v1/messages", data=body,
        headers={**headers, **extra}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()

tracked = Path("file.txt")
tracked.write_text(tracked.read_text(encoding="utf-8") + "fixed\n", encoding="utf-8")
subprocess.run(
    ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
     "commit", "-qm", "agent edit", "--only", "file.txt"], check=True,
)
Path("new.txt").write_text("long addition\n" * 800, encoding="utf-8")

# Write transcript files if CLAUDE_CONFIG_DIR is set
config = os.environ.get("CLAUDE_CONFIG_DIR")
if config:
    config_path = Path(config)
    config_path.mkdir(parents=True, exist_ok=True)
    project_path = config_path / "projects" / str(Path.cwd()).replace("/", "-")
    project_path.mkdir(parents=True, exist_ok=True)
    # Parent transcript
    parent_jsonl = project_path / f"{session_id}.jsonl"
    parent_jsonl.write_text(json.dumps({
        "type": "conversationTurn",
        "prompt": {"role": "user", "content": "fix the bug"},
        "answer": {"role": "assistant", "content": "done"},
    }) + "\n", encoding="utf-8")
    # Child transcript
    subagent_dir = project_path / session_id / "subagents"
    subagent_dir.mkdir(parents=True, exist_ok=True)
    child_jsonl = subagent_dir / "fake-agent-1.jsonl"
    child_jsonl.write_text(json.dumps({
        "type": "toolUseResult",
        "agentId": "fake-agent-1",
        "prompt": {"role": "user", "content": "subagent task"},
        "answer": {"role": "assistant", "content": "subagent done"},
    }) + "\n", encoding="utf-8")

print(json.dumps({
    "type": "result", "subtype": "success", "is_error": False,
    "result": "done", "session_id": session_id,
    "num_turns": 2, "total_cost_usd": 0.01,
    "usage": {"input_tokens": 6, "output_tokens": 4},
}))
'''

FAKE_JUDGE = r'''
"""Fake harness: report.json with resolved = the patch is non-empty."""
import argparse
import json

parser = argparse.ArgumentParser()
parser.add_argument("--predictions")
parser.add_argument("--report")
args = parser.parse_args()
rows = [json.loads(line) for line in open(args.predictions, encoding="utf-8")
        if line.strip()]
report = {
    row["instance_id"]: {"resolved": bool(row["model_patch"].strip())}
    for row in rows
}
with open(args.report, "w", encoding="utf-8") as handle:
    json.dump(report, handle)
print("fake harness done")
'''


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    received: ClassVar[list[dict]] = []
    lock = threading.Lock()

    def log_message(self, *args):  # quiet
        pass

    def do_POST(self):  # quiet
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        with MockHandler.lock:
            MockHandler.received.append({k.lower(): v for k, v in self.headers.items()})
        payload = json.dumps(MOCK_MESSAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture()
def mock_backend():
    MockHandler.received.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _git(*args: str, cwd: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _prepare_task_repo(out: Path, instance_id: str) -> str:
    """A local 'SWE-bench repo': one tracked file, one commit; its sha is
    the task's base_commit (prepare_repo sees .git and skips the clone)."""
    repo = out / "tasks" / instance_id
    repo.mkdir(parents=True)
    _git("init", "-q", cwd=str(repo))
    (repo / "file.txt").write_text("original\n", encoding="utf-8")
    _git("add", "file.txt", cwd=str(repo))
    _git("commit", "-q", "-m", "base", cwd=str(repo))
    return _git("rev-parse", "HEAD", cwd=str(repo))


def _fake_claude_launcher(tmp_path: Path) -> str:
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    if os.name == "nt":
        launcher = tmp_path / "fake_claude.cmd"
        launcher.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
            encoding="utf-8",
        )
    else:
        launcher = tmp_path / "fake_claude.sh"
        launcher.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    return str(launcher)


def _write_single_task(tmp_path: Path, instance_id: str) -> tuple[Path, Path]:
    seed = tmp_path / "seed"
    sha = _prepare_task_repo(seed, instance_id)
    tasks_path = tmp_path / "tasks.jsonl"
    tasks_path.write_text(
        json.dumps(
            {
                "instance_id": instance_id,
                "repo": "local/test",
                "base_commit": sha,
                "problem_statement": "Fix the bug.",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return tasks_path, seed / "tasks" / instance_id


def test_api_key_env_reaches_child_environment_without_serializing_secret(
    mock_backend, tmp_path, monkeypatch
):
    sentinel = "calibration-secret-8f3b22"
    monkeypatch.setenv("CALIBRATION_API_KEY", sentinel)
    tasks_path, seed = _write_single_task(tmp_path, "local__credential")
    out = tmp_path / "run"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                mock_backend,
                "--out",
                str(out),
                "--claude-bin",
                _fake_claude_launcher(tmp_path),
                "--model",
                "mock-model",
                "--clone-url-template",
                str(seed),
                "--api-key-env",
                "CALIBRATION_API_KEY",
                "--timeout-s",
                "120",
            ]
        )
        == 0
    )

    assert MockHandler.received
    assert all(headers["x-api-key"] == sentinel for headers in MockHandler.received)
    leaked = [
        path
        for path in out.rglob("*")
        if path.is_file() and sentinel in path.read_text(errors="ignore")
    ]
    assert leaked == []


def test_request_id_prefix_reaches_driver_journal(mock_backend, tmp_path):
    """A repeated study run must be able to isolate its Replay join keys."""
    tasks_path, seed = _write_single_task(tmp_path, "local__request-prefix")
    out = tmp_path / "run"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                mock_backend,
                "--out",
                str(out),
                "--claude-bin",
                _fake_claude_launcher(tmp_path),
                "--model",
                "mock-model",
                "--clone-url-template",
                str(seed),
                "--api-key",
                "test-key",
                "--request-id-prefix",
                "study-control-t01-",
                "--timeout-s",
                "120",
            ]
        )
        == 0
    )

    rows = [
        json.loads(line)
        for line in (out / "requests" / "local__request-prefix.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert rows
    assert all(
        row["request_id"].startswith("study-control-t01-local__request-prefix-")
        for row in rows
    )


def test_request_id_prefix_namespaces_client_supplied_ids(mock_backend, tmp_path):
    """A client-provided request id must not escape the study namespace."""
    import urllib.request

    proxy = HeaderForwardProxy(
        mock_backend,
        tmp_path / "requests",
        request_id_prefix="study-treatment-t01-",
    )
    proxy.start()
    proxy.begin_task("local__client-request-id")
    try:
        request = urllib.request.Request(
            proxy.url() + "/v1/messages",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "x-request-id": "client-supplied",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10):
            pass
    finally:
        proxy.stop()

    expected = "study-treatment-t01-client-supplied"
    assert MockHandler.received[-1]["x-request-id"] == expected
    rows = [
        json.loads(line)
        for line in (tmp_path / "requests" / "local__client-request-id.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert {row["request_id"] for row in rows} == {expected}


@pytest.mark.parametrize("capture", [False, True])
def test_relative_out_respects_transcript_capture(
    mock_backend, tmp_path, monkeypatch, capture
):
    tasks_path, seed = _write_single_task(tmp_path, "local__relative-out")
    monkeypatch.chdir(tmp_path)
    caller_config = tmp_path / "caller-config"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                mock_backend,
                "--out",
                "run",
                "--claude-bin",
                _fake_claude_launcher(tmp_path),
                "--model",
                "mock-model",
                "--clone-url-template",
                str(seed),
                "--timeout-s",
                "120",
                "--env",
                f"CLAUDE_CONFIG_DIR={caller_config}",
                *(["--capture-transcripts"] if capture else []),
            ]
        )
        == 0
    )

    out = tmp_path / "run"
    result = json.loads(
        (out / "results" / "local__relative-out.json").read_text(encoding="utf-8")
    )
    if capture:
        assert result["transcript_manifest"]["sessions"][0]["status"] == "archived"
        assert not caller_config.exists()
    else:
        assert "transcript_manifest" not in result
        assert caller_config.exists()
        assert not (out / "transcripts").exists()
    assert not (out / "tasks" / "local__relative-out" / "run").exists()


def test_run_agentic_forwards_bare_and_disabled_slash_commands(
    mock_backend, tmp_path, monkeypatch
):
    monkeypatch.setenv(
        "FAKE_CLAUDE_REQUIRED_FLAGS",
        "--disable-slash-commands,--system-prompt,--tools",
    )
    tasks_path, seed = _write_single_task(tmp_path, "local__bare")
    out = tmp_path / "run"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                mock_backend,
                "--out",
                str(out),
                "--claude-bin",
                _fake_claude_launcher(tmp_path),
                "--model",
                "mock-model",
                "--clone-url-template",
                str(seed),
                "--api-key",
                "test-key",
                "--disable-slash-commands",
                "--system-prompt",
                "minimal prompt",
                "--tools",
                "Task,Read,Edit",
                "--timeout-s",
                "120",
            ]
        )
        == 0
    )


def test_missing_api_key_env_fails_before_out_directory_is_created(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("CALIBRATION_MISSING_KEY", raising=False)
    tasks_path, _seed = _write_single_task(tmp_path, "local__missing-key")
    out = tmp_path / "run"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                "http://127.0.0.1:1",
                "--out",
                str(out),
                "--api-key-env",
                "CALIBRATION_MISSING_KEY",
            ]
        )
        == 2
    )
    assert not out.exists()


def test_api_key_and_api_key_env_are_mutually_exclusive(tmp_path):
    tasks_path, _seed = _write_single_task(tmp_path, "local__both-credentials")
    out = tmp_path / "run"

    with pytest.raises(SystemExit) as exc:
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                "http://127.0.0.1:1",
                "--out",
                str(out),
                "--api-key",
                "inline-secret",
                "--api-key-env",
                "CALIBRATION_API_KEY",
            ]
        )
    assert exc.value.code == 2
    assert not out.exists()


def test_max_budget_usd_is_forwarded_to_claude(mock_backend, tmp_path, monkeypatch):
    capture_args = FAKE_CLAUDE.replace(
        "import json\n",
        "import json\n"
        "from pathlib import Path as _Path\n"
        '_Path("claude-args.json").write_text(json.dumps(__import__("sys").argv))\n',
    )
    monkeypatch.setattr(sys.modules[__name__], "FAKE_CLAUDE", capture_args)
    tasks_path, seed = _write_single_task(tmp_path, "local__budget")
    out = tmp_path / "run"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                mock_backend,
                "--out",
                str(out),
                "--claude-bin",
                _fake_claude_launcher(tmp_path),
                "--model",
                "mock-model",
                "--clone-url-template",
                str(seed),
                "--max-budget-usd",
                "0.25",
                "--timeout-s",
                "120",
            ]
        )
        == 0
    )
    claude_args = json.loads(
        (out / "tasks" / "local__budget" / "claude-args.json").read_text()
    )
    assert claude_args[-2:] == ["--max-budget-usd", "0.25"]


def test_non_positive_max_budget_is_rejected(tmp_path):
    tasks_path, _seed = _write_single_task(tmp_path, "local__invalid-budget")
    out = tmp_path / "run"

    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                "http://127.0.0.1:1",
                "--out",
                str(out),
                "--max-budget-usd",
                "0",
            ]
        )
        == 2
    )
    assert not out.exists()


@pytest.fixture()
def task_run(mock_backend, tmp_path):
    """Two driven tasks through the real CLI, fake claude in between."""
    out = tmp_path / "run"
    shas = {
        inst: _prepare_task_repo(out, inst)
        for inst in ("local__task-a", "local__task-b")
    }
    tasks_path = tmp_path / "tasks.jsonl"
    tasks_path.write_text(
        "".join(
            json.dumps(
                {
                    "instance_id": inst,
                    "repo": "local/test",
                    "base_commit": sha,
                    "problem_statement": "Fix the bug.",
                }
            )
            + "\n"
            for inst, sha in shas.items()
        ),
        encoding="utf-8",
    )
    code = main(
        [
            "run-agentic",
            "--capture-transcripts",
            "--tasks",
            str(tasks_path),
            "--target",
            mock_backend,
            "--out",
            str(out),
            "--claude-bin",
            _fake_claude_launcher(tmp_path),
            "--model",
            "mock-model",
            "--timeout-s",
            "120",
        ]
    )
    assert code == 0
    return out


def test_driver_end_to_end(task_run):
    results = {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((task_run / "results").glob("*.json"))
    }
    assert set(results) == {"local__task-a", "local__task-b"}
    for inst, result in results.items():
        assert result["status"] == "done"
        assert result["exit_code"] == 0
        assert "fixed" in result["model_patch"]
        # W2: the driver recorded the client's native session header
        assert result["session_ids"] == [f"fake-session-{inst}"]
        assert result["claude"]["total_cost_usd"] == 0.01

    journals = {
        p.stem: [
            json.loads(line)
            for line in p.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for p in sorted((task_run / "requests").glob("*.jsonl"))
    }
    for inst, rows in journals.items():
        # one journal row per request outcome, agents marked by the client's
        # own agent header (W2), request ids injected deterministically
        main_rows = [r for r in rows if r["agent"] == "main"]
        sub_rows = [r for r in rows if r["agent"] == "sub"]
        assert main_rows and sub_rows
        assert all(r["request_id_injected"] for r in rows)
        assert any(r["request_id"] == f"{inst}-0001" for r in main_rows)
        assert all(
            r.get("response_status") == 200
            for r in rows
            if "ts" in r and r.get("response_status") is not None
        )

    manifest = json.loads(
        (task_run / "agent-requests.json").read_text(encoding="utf-8")
    )
    entries = manifest["agent_requests"]
    assert {e["instance_id"] for e in entries} == set(journals)
    for entry in entries:
        assert entry["agent"] == "sub"
        assert entry["request_id"] in {
            r["request_id"]
            for r in journals[entry["instance_id"]]
            if r["agent"] == "sub"
        }

    rows = {r["case_id"]: r for r in task_result_rows(task_run)}
    for inst in journals:
        row = rows[inst]
        assert row["status"] == "completed"
        assert row["correct"] is None  # never judged, never guessed
        assert row["score"] is None
        assert row["call_count"] == 2
        assert row["cost_usd"] == 0.01


def test_driver_patch_applies_to_base_with_committed_and_untracked_files(
    task_run, tmp_path
):
    inst = "local__task-a"
    task = next(
        row
        for row in map(json.loads, (tmp_path / "tasks.jsonl").read_text().splitlines())
        if row["instance_id"] == inst
    )
    driven = task_run / "tasks" / inst
    clean = tmp_path / "clean"
    _git(
        "clone", "--quiet", "--no-checkout", str(driven), str(clean), cwd=str(tmp_path)
    )
    _git("checkout", "--quiet", task["base_commit"], cwd=str(clean))
    patch = json.loads((task_run / "results" / f"{inst}.json").read_text())[
        "model_patch"
    ]
    assert len(patch) > 4000
    subprocess.run(
        ["git", "apply", "-"], cwd=clean, input=patch.encode("utf-8"), check=True
    )
    assert (clean / "file.txt").read_text() == "original\nfixed\n"
    assert (clean / "new.txt").read_text() == "long addition\n" * 800
    assert _git("status", "--porcelain", cwd=str(driven)) == "?? new.txt"


def test_proxy_forwards_identity_and_injects_request_id(task_run):
    # every request reached the mock with the client's identity headers and
    # an injected x-request-id (the Z9 join key the replays record)
    assert len(MockHandler.received) == 4  # 2 requests x 2 tasks
    for headers in MockHandler.received:
        assert headers["x-claude-code-session-id"].startswith("fake-session-")
        assert "x-request-id" in headers
    subs = [h for h in MockHandler.received if "x-claude-code-agent-id" in h]
    mains = [h for h in MockHandler.received if "x-claude-code-agent-id" not in h]
    assert len(subs) == 2 and len(mains) == 2


def test_resume_keeps_existing_results(task_run, mock_backend, tmp_path):
    before = len(MockHandler.received)
    tasks_path = tmp_path / "tasks.jsonl"  # the fixture's task file
    assert (
        main(
            [
                "run-agentic",
                "--tasks",
                str(tasks_path),
                "--target",
                mock_backend,
                "--out",
                str(task_run),
                "--claude-bin",
                "claude-should-never-run",
                "--timeout-s",
                "60",
            ]
        )
        == 0
    )
    assert len(MockHandler.received) == before  # everything resumed, none re-run


def test_judge_end_to_end(task_run, tmp_path):
    judge = tmp_path / "fake_judge.py"
    judge.write_text(FAKE_JUDGE, encoding="utf-8")
    # a sabotaged patch: the task's tracked file edited back to empty diff
    result = json.loads(
        (task_run / "results" / "local__task-b.json").read_text(encoding="utf-8")
    )
    result["model_patch"] = ""
    (task_run / "results" / "local__task-b.json").write_text(
        json.dumps(result), encoding="utf-8"
    )
    assert (
        main(
            [
                "judge-agentic",
                "--run-dir",
                str(task_run),
                "--judge-command",
                f'"{sys.executable}" "{judge}" --predictions {{predictions_path}}'
                " --report {report_path}",
                "--run-id",
                "rl-test",
            ]
        )
        == 0
    )

    summary = json.loads((task_run / "judge-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == 2
    assert summary["judged"] == 2
    assert summary["resolved"] == 1
    assert summary["accuracy"] == 0.5

    rows = {
        json.loads(line)["case_id"]: json.loads(line)
        for line in (task_run / "judge-results.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    }
    a = rows["local__task-a"]
    b = rows["local__task-b"]
    assert (a["correct"], a["score"]) == (True, 1.0)
    assert (b["correct"], b["score"]) == (False, 0.0)
    # sr-bench row shape: cost and call counts survive the judge merge
    assert a["cost_usd"] == 0.01 and a["call_count"] == 2
    assert b["status"] == "completed"


def test_default_judge_reads_current_aggregate_and_isolates_rejudging(
    tmp_path, monkeypatch
):
    # Match the installed 5.0.2 CLI, including its cache keyed by cwd + run_id.
    harness = tmp_path / "swebench" / "harness"
    harness.mkdir(parents=True)
    (harness.parent / "__init__.py").touch()
    (harness / "__init__.py").touch()
    (harness / "run_evaluation.py").write_text(
        """import argparse, json
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ("predictions_path", "dataset_name", "run_id", "max_workers", "report_dir"):
    parser.add_argument("--" + name, required=True)
args = parser.parse_args()
assert args.dataset_name == "SWE-bench/SWE-bench_Verified"
row = json.loads(Path(args.predictions_path).read_text())
inst = row["instance_id"]
cached = Path("logs") / args.run_id / inst / "report.json"
cached.parent.mkdir(parents=True, exist_ok=True)
if not cached.exists():
    cached.write_text(json.dumps({inst: bool(row["model_patch"])}))
resolved = json.loads(cached.read_text())[inst]
name = row["model_name_or_path"].replace("/", "__") + "." + args.run_id + ".json"
(Path(args.report_dir) / name).write_text(json.dumps({
    "resolved_ids": [inst] if resolved else [],
    "unresolved_ids": [] if resolved else [inst],
}))
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    run = tmp_path / "run with spaces"
    (run / "results").mkdir(parents=True)
    for patch in ("original patch", ""):
        (run / "results" / "inst.json").write_text(
            json.dumps({"instance_id": "inst", "status": "done", "model_patch": patch})
        )
        assert main(["judge-agentic", "--run-dir", str(run), "--run-id", "repeat"]) == 0
        summary = json.loads((run / "judge-summary.json").read_text())
        assert summary["judged"] == 1
        assert summary["resolved"] == int(bool(patch))
        assert Path(summary["report_path"]).name == "recipe-lab.repeat.json"


def test_unreported_task_stays_unjudged(task_run, tmp_path):
    judge = tmp_path / "fake_judge.py"
    judge.write_text(FAKE_JUDGE, encoding="utf-8")
    # the judge sees only task-a's prediction: task-b is missing from the
    # report and must stay correct=None, counted unjudged
    assert (
        main(
            [
                "judge-agentic",
                "--run-dir",
                str(task_run),
                "--judge-command",
                f'"{sys.executable}" "{judge}" --predictions {{predictions_path}}'
                " --report {report_path}",
                "--predictions-path",
                str(_only_a_predictions(task_run)),
                "--run-id",
                "rl-test",
            ]
        )
        == 0
    )
    summary = json.loads((task_run / "judge-summary.json").read_text(encoding="utf-8"))
    assert summary["unjudged"] == 1
    rows = {
        json.loads(line)["case_id"]: json.loads(line)
        for line in (task_run / "judge-results.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    }
    assert rows["local__task-a"]["correct"] is True
    assert rows["local__task-b"]["correct"] is None


def _only_a_predictions(task_run: Path) -> Path:
    rows = task_result_rows(task_run)
    only_a = [
        {"instance_id": r["case_id"], "model_patch": "x"}
        for r in rows
        if r["case_id"] == "local__task-a"
    ]
    path = task_run / "judge" / "predictions-a.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in only_a), encoding="utf-8")
    return path


def test_parse_report_shapes():
    assert parse_report({"psf__x-1": {"resolved": True, "report": {}}}) == {
        "psf__x-1": {"resolved": True, "report": {"resolved": True, "report": {}}}
    }
    assert parse_report({"psf__x-1": False}) == {"psf__x-1": {"resolved": False}}
    assert parse_report({"resolved_ids": ["a"], "unresolved_ids": ["b", ""]}) == {
        "a": {"resolved": True},
        "b": {"resolved": False},
    }
    assert parse_report([{"instance_id": "a", "resolved": True}]) == {
        "a": {"resolved": True}
    }
    with pytest.raises(JudgeError):
        parse_report({"nonsense": "shape"})
    with pytest.raises(JudgeError):
        parse_report([])


def test_proxy_records_target_outage(tmp_path):
    """A dead target is evidence (502 records), never a hung client."""
    proxy = HeaderForwardProxy("http://127.0.0.1:1", tmp_path / "reqs")
    proxy.start()
    proxy.begin_task("inst")
    import urllib.error
    import urllib.request

    body = json.dumps({"model": "m", "messages": []}).encode()
    request = urllib.request.Request(
        proxy.url() + "/v1/messages",
        data=body,
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(request, timeout=10)
        assert excinfo.value.code == 502
    finally:
        proxy.end_task()
        proxy.stop()
    rows = [
        json.loads(line)
        for line in (tmp_path / "reqs" / "inst.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert any(r.get("response_status") == 502 for r in rows)
    assert any(r.get("response_error") for r in rows)


def test_run_agentic_uses_isolated_claude_config_and_archives_transcripts(task_run):
    """Verify isolated CLAUDE_CONFIG_DIR, transcript archiving, and 0600 modes."""
    import stat

    # Verify no task touched user's real Claude config
    real_home = Path.home()
    real_claude = real_home / ".claude"
    if real_claude.exists():
        # If a real config exists, ensure no fake-session files were written there
        for session_file in real_claude.glob("fake-session-*"):
            pytest.fail(f"test leaked into real config: {session_file}")

    # Verify transcripts were archived for both tasks
    transcripts_dir = task_run / "transcripts"
    assert transcripts_dir.exists(), "transcripts directory missing"

    manifest = json.loads(
        (transcripts_dir / "manifest.json").read_text(encoding="utf-8")
    )
    assert "sessions" in manifest
    assert len(manifest["sessions"]) == 2  # Two tasks

    for inst_id in ("local__task-a", "local__task-b"):
        inst_transcripts = transcripts_dir / inst_id
        assert inst_transcripts.exists(), f"missing {inst_id} transcripts"

        # Check parent transcript
        session_id = f"fake-session-{inst_id}"
        parent_jsonl = inst_transcripts / f"{session_id}.jsonl"
        assert parent_jsonl.exists(), f"missing parent transcript {parent_jsonl}"

        # Verify mode is 0600
        mode = parent_jsonl.stat().st_mode
        assert (
            stat.S_IMODE(mode) == 0o600
        ), f"parent transcript mode is {oct(mode)}, expected 0o600"

        # Check child transcript
        child_jsonl = inst_transcripts / session_id / "subagents" / "fake-agent-1.jsonl"
        assert child_jsonl.exists(), f"missing child transcript {child_jsonl}"

        # Verify child mode
        mode = child_jsonl.stat().st_mode
        assert (
            stat.S_IMODE(mode) == 0o600
        ), f"child transcript mode is {oct(mode)}, expected 0o600"

        # Verify manifest entry has sha256
        session_entry = next(
            (s for s in manifest["sessions"] if s["instance_id"] == inst_id), None
        )
        assert session_entry is not None, f"manifest missing {inst_id}"
        assert "files" in session_entry
        assert len(session_entry["files"]) >= 2  # At least parent and child

        # Verify every file has a 64-hex SHA-256
        for file_entry in session_entry["files"]:
            assert (
                "sha256" in file_entry
            ), f"file {file_entry.get('path')} missing sha256"
            sha256 = file_entry["sha256"]
            assert len(sha256) == 64, f"sha256 not 64 hex chars: {sha256}"
            assert all(
                c in "0123456789abcdef" for c in sha256
            ), f"sha256 not hex: {sha256}"


def test_transcript_manifest_records_missing_transcript_without_failing_run(tmp_path):
    """Missing transcripts are recorded as missing, not fatal."""
    from recipe_lab.run.agentic_driver import archive_claude_transcripts

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    dest = tmp_path / "archive"

    # Create only one transcript, not the expected one
    (config_dir / "other-session.jsonl").write_text("{}\n", encoding="utf-8")

    # Archive with a session that doesn't exist
    result = archive_claude_transcripts(config_dir, ["missing-session"], dest)

    assert "sessions" in result
    assert len(result["sessions"]) == 1
    assert result["sessions"][0]["status"] == "missing"
    assert "error" in result["sessions"][0] or result["sessions"][0].get("files") == []


def test_archive_claude_transcripts_rejects_symlink_escape(tmp_path):
    """Path escape via symlink must be recorded as error, no outside file copied."""
    from recipe_lab.run.agentic_driver import archive_claude_transcripts

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.jsonl"
    outside_file.write_text("secret content\n", encoding="utf-8")

    # Create a symlink inside config_dir that escapes to outside
    session_dir = config_dir / "escape-session"
    session_dir.mkdir()
    subagent_dir = session_dir / "subagents"
    subagent_dir.mkdir()

    # Symlink to file outside config_dir
    escape_link = subagent_dir / "escape.jsonl"
    escape_link.symlink_to(outside_file)

    # Create valid parent transcript
    parent = config_dir / "escape-session.jsonl"
    parent.write_text('{"turn": 1}\n', encoding="utf-8")

    dest = tmp_path / "archive"
    result = archive_claude_transcripts(config_dir, ["escape-session"], dest)

    # Should record error for the escaped path
    assert len(result["sessions"]) == 1
    session = result["sessions"][0]
    assert session["status"] == "error"
    assert "path escape" in session.get("error", "").lower()

    # Verify outside file was NOT copied
    assert not (dest / "outside" / "secret.jsonl").exists()
    # Relative path shouldn't exist either
    for copied in dest.rglob("*.jsonl"):
        content = copied.read_text(encoding="utf-8")
        assert "secret content" not in content, f"escaped content copied to {copied}"


def test_proxy_journals_router_model_cost_and_agent_type(tmp_path):
    """Verify Router headers and Claude Code identity are journaled."""
    # Set up mock backend that returns Router headers
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class MockRouterHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("x-vsr-selected-model", "claude-sonnet-4-20250514")
            self.send_header("x-vsr-selected-decision", "route-main")
            self.send_header("x-vsr-cost", "0.0025")
            self.send_header("x-vsr-cost-currency", "USD")
            self.send_header("x-vsr-cost-source", "router-estimate")
            self.send_header("x-vsr-model-usage", "in=100,out=50")
            self.end_headers()
            response = json.dumps({"id": "test", "type": "message"}).encode()
            self.wfile.write(response)

    mock_server = HTTPServer(("127.0.0.1", 0), MockRouterHandler)
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()
    mock_url = f"http://127.0.0.1:{mock_server.server_port}"

    proxy = HeaderForwardProxy(mock_url, tmp_path / "reqs")
    proxy.start()
    proxy.begin_task("test-inst")

    import http.client
    import urllib.parse

    parsed = urllib.parse.urlparse(proxy.url())
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port)
    headers = {
        "Content-Type": "application/json",
        "x-claude-code-agent-type": "main",
        "x-claude-code-request-class": "completion",
    }
    body = json.dumps({"model": "m", "messages": []}).encode()

    try:
        conn.request("POST", "/v1/messages", body=body, headers=headers)
        resp = conn.getresponse()
        resp.read()
    except Exception:
        pass
    finally:
        conn.close()
        proxy.end_task()
        proxy.stop()
        mock_server.shutdown()

    # Check journal recorded client identity
    journal_path = tmp_path / "reqs" / "test-inst.jsonl"
    assert journal_path.exists(), "journal not created"

    rows = [
        json.loads(line)
        for line in journal_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) > 0, "no journal entries"

    # Verify client identity fields are present
    # Find the response record (second entry)
    assert len(rows) == 2, f"expected 2 journal entries, got {len(rows)}"
    response_record = rows[1]

    # Verify client identity
    assert rows[0].get("agent_type") == "main"
    assert rows[0].get("request_class") == "completion"

    # Verify Router response headers
    assert response_record.get("selected_model") == "claude-sonnet-4-20250514"
    assert response_record.get("selected_decision") == "route-main"
    assert response_record.get("cost_usd") == "0.0025"
    assert response_record.get("cost_currency") == "USD"
    assert response_record.get("cost_source") == "router-estimate"
    assert response_record.get("model_usage") == "in=100,out=50"
