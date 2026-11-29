from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from recipe_lab.cli import main

EXIT_CONTRACT_ERROR = 2


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def _manifest(examples: list[dict]) -> dict:
    payload = {
        "version": "shadow-dataset.v2",
        "policy": {"seed": "fixture", "splits": [{"name": "dev", "weight": 1}]},
        "examples": examples,
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return {
        "version": payload["version"],
        "digest": hashlib.sha256(raw).hexdigest(),
        "policy": payload["policy"],
        "counts": {"records": len(examples), "examples": len(examples)},
        "examples": examples,
    }


@pytest.mark.parametrize("conflict", [False, True])
def test_bank_import_shadow_then_apply(tmp_path: Path, capsys, conflict: bool) -> None:
    examples, details, mapping = [], [], {}
    prompt = "What is 2 + 2?"
    for number in (1, 2):
        request_id = f"request-{number}"
        replay_id = f"replay-{number}"
        primary_answer = "5" if conflict and number == 2 else "4"
        examples.append(
            {
                "id": _digest(f"{prompt}\x00primary\x00{replay_id}"),
                "input_digest": _digest(prompt),
                "split": "dev",
                "lineage": {"request_id": request_id, "replay_id": replay_id},
                "primary": {
                    "model": "primary",
                    "output_digest": _digest(primary_answer),
                },
                "shadows": [
                    {"model": "candidate", "output_digest": _digest("5")},
                    {"model": "truncated", "output_digest": _digest("full answer")},
                    {
                        "model": "mismatch",
                        "output_digest": _digest("other complete answer"),
                    },
                ],
            }
        )
        details.append(
            {
                "id": replay_id,
                "request_id": request_id,
                "prompt": prompt,
                "selected_model": "primary",
                "response_body": json.dumps(
                    {"choices": [{"message": {"content": primary_answer}}]}
                ),
                "outcomes": [
                    {
                        "source": "shadow_dispatch",
                        "target_ref": "candidate",
                        "verdict": "completed",
                        "metadata": {
                            "shadow_model": "candidate",
                            "response_sha256": _digest("5"),
                            "response_excerpt": "5",
                        },
                    },
                    {
                        "source": "shadow_dispatch",
                        "target_ref": "candidate",
                        "verdict": "failed",
                        "metadata": {"shadow_model": "candidate", "error": "timeout"},
                    },
                    {
                        "source": "shadow_dispatch",
                        "target_ref": "truncated",
                        "verdict": "completed",
                        "metadata": {
                            "response_sha256": _digest("full answer"),
                            "response_excerpt": "full",
                            "response_excerpt_truncated": "true",
                        },
                    },
                    {
                        "source": "shadow_dispatch",
                        "target_ref": "mismatch",
                        "verdict": "completed",
                        "metadata": {
                            "response_sha256": _digest("different answer"),
                            "response_excerpt": "different answer",
                        },
                    },
                ],
            }
        )
        mapping[request_id] = "addition"

    manifest = tmp_path / "manifest.json"
    replays = tmp_path / "replays.jsonl"
    request_map = tmp_path / "map.json"
    cases = tmp_path / "cases.jsonl"
    bank = tmp_path / "bank.jsonl"
    _write_json(manifest, _manifest(examples))
    replays.write_text(
        "".join(json.dumps(row) + "\n" for row in details), encoding="utf-8"
    )
    _write_json(request_map, mapping)
    _write_json(
        cases,
        {"case_id": "addition", "prompt": prompt, "expected_contains": "4"},
    )
    args = [
        "bank",
        "import-shadow",
        "--manifest",
        str(manifest),
        "--replays",
        str(replays),
        "--case-map",
        str(request_map),
        "--cases",
        str(cases),
        "--output",
        str(bank),
    ]
    if conflict:
        bank.write_text("previous bank\n", encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            main(args)
        assert exc.value.code == EXIT_CONTRACT_ERROR
        assert "conflicting answers" in capsys.readouterr().err
        assert bank.read_text(encoding="utf-8") == "previous bank\n"
        return

    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["entries"] == 2
    assert report["excluded"] == {"digest_mismatch": 2, "truncated": 2}
    assert report["sources"] == [
        {
            "case_id": "addition",
            "model": "candidate",
            "output_digest": _digest("5"),
            "replay_ids": ["replay-1", "replay-2"],
        },
        {
            "case_id": "addition",
            "model": "primary",
            "output_digest": _digest("4"),
            "replay_ids": ["replay-1", "replay-2"],
        },
    ]
    records = tmp_path / "records.jsonl"
    records.write_text(
        "".join(
            json.dumps({"case_id": "addition", "routed": model}) + "\n"
            for model in ("primary", "candidate", "truncated")
        ),
        encoding="utf-8",
    )
    assert main(["bank", "apply", "--bank", str(bank), "--records", str(records)]) == 0
    assert [
        json.loads(row)["answer_ok"]
        for row in records.read_text(encoding="utf-8").splitlines()
    ] == [True, False, None]


def test_bank_import_shadow_auto_join_and_guards(tmp_path: Path, capsys) -> None:
    prompt_a = "What is 3 + 4?"
    prompt_b = "What is 5 + 6?"
    example = {
        "id": _digest(f"{prompt_a}\x00primary\x00replay-a"),
        "input_digest": _digest(prompt_a),
        "split": "dev",
        "lineage": {"request_id": "req-a", "replay_id": "replay-a"},
        "primary": {"model": "primary", "output_digest": _digest("7")},
        "shadows": [{"model": "candidate", "output_digest": _digest("8")}],
    }
    held_out = {
        **example,
        "id": _digest(f"{prompt_b}\x00primary\x00replay-b"),
        "input_digest": _digest(prompt_b),
        "split": "calib",
        "lineage": {"request_id": "req-b", "replay_id": "replay-b"},
    }
    manifest = tmp_path / "manifest.json"
    replays = tmp_path / "replays.jsonl"
    cases = tmp_path / "cases.jsonl"
    bank = tmp_path / "bank.jsonl"
    _write_json(manifest, _manifest([example, held_out]))
    _write_json(
        replays,
        {
            "id": "replay-a",
            "request_id": "req-a",
            "prompt": prompt_a,
            "selected_model": "primary",
            "response_body": json.dumps({"choices": [{"message": {"content": "7"}}]}),
            "outcomes": [
                {
                    "source": "shadow_dispatch",
                    "target_ref": "candidate",
                    "verdict": "completed",
                    "metadata": {
                        "response_sha256": _digest("8"),
                        "response_excerpt": "8",
                    },
                }
            ],
        },
    )
    cases.write_text(
        json.dumps({"case_id": "c-a", "prompt": prompt_a, "expected_contains": "7"})
        + "\n"
        + json.dumps({"case_id": "c-b", "prompt": prompt_b, "expected_contains": "11"})
        + "\n",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "bank",
                "import-shadow",
                "--manifest",
                str(manifest),
                "--replays",
                str(replays),
                "--cases",
                str(cases),
                "--split",
                "dev",
                "--output",
                str(bank),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["entries"] == 2
    assert report["excluded"] == {"other_split": 1}

    bad_map = tmp_path / "bad-map.json"
    _write_json(bad_map, {"req-a": "c-b"})
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "bank",
                "import-shadow",
                "--manifest",
                str(manifest),
                "--replays",
                str(replays),
                "--case-map",
                str(bad_map),
                "--cases",
                str(cases),
                "--split",
                "dev",
                "--output",
                str(bank),
            ]
        )
    assert exc.value.code == EXIT_CONTRACT_ERROR
    assert "prompt does not match case" in capsys.readouterr().err

    quarantined = tmp_path / "quarantined.json"
    _write_json(quarantined, _manifest([{**example, "split": "frozen_test"}]))
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "bank",
                "import-shadow",
                "--manifest",
                str(quarantined),
                "--replays",
                str(replays),
                "--cases",
                str(cases),
                "--output",
                str(bank),
            ]
        )
    assert exc.value.code == EXIT_CONTRACT_ERROR
    assert "frozen_test" in capsys.readouterr().err
