"""Replay synthetic histories through Claude Code against a loopback Messages stub.

Run explicitly on Linux with a native Claude Code executable and bubblewrap.
No API credentials, repository mounts or client transcripts are needed.
"""

import argparse
import json
import shutil
import subprocess
import tempfile
import threading
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

AUTO_TRIGGER_TURN = 5


def history(messages):
    """Ignore cache annotations and equivalent string/single-text-block forms."""

    def normalize(value):
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items() if k != "cache_control"}
        return value

    rows = normalize(messages)
    for row in rows:
        c = row["content"]
        if isinstance(c, list) and len(c) == 1 and c[0].get("type") == "text":
            row["content"] = c[0]["text"]
    return rows


def size(messages):
    return len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode())


def stream(summary, tokens):
    text = "<summary>Review complete. Continue.</summary>" if summary else "OK"
    yield {
        "type": "message_start",
        "message": {
            "id": "msg_" + uuid.uuid4().hex,
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": "vllm-sr/auto",
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": tokens, "output_tokens": 0},
        },
    }
    yield {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "text", "text": ""},
    }
    yield {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": text},
    }
    yield {"type": "content_block_stop", "index": 0}
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
        "usage": {"output_tokens": 3},
    }
    yield {"type": "message_stop"}


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        case = self.server.case
        events = case.events.read_text().splitlines()
        summary = events == ["PreCompact"]
        if not summary:
            case.observe(
                self.headers, history(payload["messages"]), "PostCompact" in events
            )
        trigger = (
            case.mode == "auto" and case.turns == AUTO_TRIGGER_TURN and not summary
        )
        body = "".join(
            f"event: {e['type']}\ndata: {json.dumps(e)}\n\n"
            for e in stream(summary, 196000 if trigger else 350)
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Case:
    def __init__(self, mode, root):
        self.mode = mode
        self.sid = str(uuid.uuid4())
        self.events = root / "events"
        self.events.touch()
        self.turns = 0
        self.counts = Counter()
        self.previous = {}

    def observe(self, headers, messages, completed):
        self.turns += 1
        key = headers["x-claude-code-session-id"]
        old = self.previous.get(key)
        self.previous[key] = messages
        if not old:
            return
        truth = completed and not self.counts["positive"]
        hint = headers.get("x-claude-code-context-compacted") in {
            "manual",
            "auto",
            "reactive",
        }
        broken = old != messages[: len(old)]
        halved = 2 * size(messages) <= size(old)
        label = "positive" if truth else "negative"
        self.counts[label] += 1
        self.counts["hint_errors_" + label] += hint != truth
        self.counts["prefix_errors_" + label] += broken != truth
        self.counts["size_errors_" + label] += halved != truth


def client(executable, home, case, prompts, resume):
    hooks = {
        event: [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f"echo {event} >> /home/study/events",
                    }
                ]
            }
        ]
        for event in ("PreCompact", "PostCompact")
    }
    (home / "settings.json").write_text(json.dumps({"hooks": hooks}))
    env = {
        "HOME": "/home/study",
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "ANTHROPIC_BASE_URL": case.url,
        "ANTHROPIC_API_KEY": "local-stub",
        "ANTHROPIC_MODEL": "vllm-sr/auto",
        "CLAUDE_CODE_GATEWAY_HINT_HEADERS": str(int(case.mode != "off")),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_THINKING": "1",
        "CLAUDE_CODE_MAX_RETRIES": "0",
    }
    if case.mode == "auto":
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "34000"
    # Expose only the temporary session, CLI binary and system libraries.
    cmd = [
        "bwrap",
        "--unshare-pid",
        "--die-with-parent",
        "--new-session",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(home),
        "/home/study",
        "--ro-bind",
        str(executable),
        "/claude",
        "--dir",
        "/repo",
        "--chdir",
        "/repo",
        "/claude",
        "-p",
        "--settings",
        "/home/study/settings.json",
        "--setting-sources",
        "",
        "--tools",
        "",
        "--system-prompt",
        "Follow the user instructions.",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--resume" if resume else "--session-id",
        case.sid,
    ]
    with subprocess.Popen(
        cmd, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        timer = threading.Timer(60, proc.kill)
        timer.start()
        try:
            for text in prompts:
                row = {"type": "user", "message": {"role": "user", "content": text}}
                print(json.dumps(row), file=proc.stdin, flush=True)
                result = next(
                    (r for r in map(json.loads, proc.stdout) if r["type"] == "result"),
                    None,
                )
                if not result or result["subtype"] != "success":
                    raise RuntimeError(f"{case.mode}: Claude Code did not finish")
        finally:
            timer.cancel()
            proc.terminate()


def run(executable, server, root, mode, i):
    home = root / "client"
    home.mkdir()
    case = server.case = Case(mode, home)
    case.url = f"http://127.0.0.1:{server.server_port}"

    def send(texts, resume=True):
        client(executable, home, case, texts, resume)

    start = [f"Check entry {i}. " + "Short example. " * (1250 + i)]
    follow = ["Check step one.", "Do step two.", "Review step two."]
    if mode in ("rewind", "edit"):
        send(start, False)
        backup = root / "backup"
        shutil.copytree(home, backup)
        send(follow[:2])
        home.rename(root / "previous")
        if mode == "rewind":
            backup.rename(home)
        else:
            home.mkdir()
            case.events.touch()
        send(["A revised request."], mode == "rewind")
    elif mode == "restore":
        send(start, False)
        for text in [follow[0], "/compact", *follow[1:]]:
            send([text])
    else:
        middle = ["/clear" if mode == "clear" else "/compact"]
        if mode == "auto":
            middle = [f"Review {j}" + " note " * 1200 for j in range(4)]
        send([*start, follow[0], *middle, *follow[1:]], False)
    expected = mode not in ("rewind", "edit", "clear")
    if case.counts["positive"] != expected or len(case.previous) != 1 + (
        mode == "clear"
    ):
        raise RuntimeError(f"{mode}: unexpected compaction or identity change")
    return case.counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--repeat", type=int, default=10)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    with HTTPServer(("127.0.0.1", 0), Messages) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for mode in ("manual", "auto", "restore", "off", "rewind", "edit", "clear"):
                total = Counter()
                for i in range(args.repeat):
                    with tempfile.TemporaryDirectory() as directory:
                        total.update(
                            run(
                                args.executable.resolve(),
                                server,
                                Path(directory),
                                mode,
                                i,
                            )
                        )
                print(mode, dict(total), flush=True)
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
