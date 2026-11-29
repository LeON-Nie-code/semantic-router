"""Import approved Router Replay captures into an offline answer bank."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .bank import BankEntry, grade, write_bank
from .contract import ContractError, check_runnable_split

SHADOW_DATASET_VERSION = "shadow-dataset.v2"


def _read_json_object(path: str | Path, label: str) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ContractError(f"{label} {path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ContractError(f"{label} {path} must be a JSON object")
    return raw


def _index_jsonl(path: str | Path, field: str, label: str) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    with Path(path).open("r", encoding="utf-8") as stream:
        for lineno, raw_line in enumerate(stream, 1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ContractError(
                    f"{label} {path}:{lineno} is not valid JSON: {exc}"
                ) from exc
            if not isinstance(row, dict):
                raise ContractError(f"{label} {path}:{lineno} must be a JSON object")
            key = row.get(field)
            if not isinstance(key, str) or not key or key in rows:
                raise ContractError(
                    f"{label} {path}:{lineno}: invalid or duplicate {field!r}"
                )
            rows[key] = row
    return rows


def _load_case_map(path: str | Path | None) -> dict[str, str] | None:
    if path is None:
        return None
    raw = _read_json_object(path, "case map")
    mapping: dict[str, str] = {}
    for req_id, case_id in raw.items():
        if (
            not isinstance(req_id, str)
            or not req_id
            or not isinstance(case_id, str)
            or not case_id
        ):
            raise ContractError(
                "case map entries must map non-empty request IDs to non-empty case IDs"
            )
        mapping[req_id] = case_id
    return mapping


def _prompt_index(cases: dict[str, dict[str, Any]]) -> dict[str, str | None]:
    by_prompt: dict[str, str | None] = {}
    for case_id, case in cases.items():
        prompt = case.get("prompt")
        if isinstance(prompt, str) and prompt:
            by_prompt[prompt] = None if prompt in by_prompt else case_id
    return by_prompt


def _require_arm(raw: Any, where: str) -> tuple[str, str]:
    if not isinstance(raw, dict):
        raise ContractError(f"{where} must be an object")
    model = raw.get("model")
    output_digest = raw.get("output_digest")
    if (
        not isinstance(model, str)
        or not model
        or not isinstance(output_digest, str)
        or not output_digest
    ):
        raise ContractError(f"{where} must carry non-empty model and output_digest")
    return model, output_digest


def _primary_text(replay: dict[str, Any], model: str) -> tuple[str | None, str | None]:
    if replay.get("selected_model") != model:
        return None, "missing_answer"
    if replay.get("response_body_truncated"):
        return None, "truncated"
    body = replay.get("response_body")
    if not isinstance(body, str) or not body:
        return None, "missing_answer"
    try:
        payload = json.loads(body)
        choices = payload["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            return None, "unsupported_primary_response"
        content = choices[0]["message"]["content"]
    except (KeyError, TypeError, ValueError):
        return None, "unsupported_primary_response"
    if not isinstance(content, str):
        return None, "unsupported_primary_response"
    return content, None


def _shadow_text(
    outcomes: list[Any], model: str, output_digest: str
) -> tuple[str | None, str | None]:
    fallback: dict[str, Any] | None = None
    chosen: dict[str, Any] | None = None
    for item in outcomes:
        if not isinstance(item, dict):
            continue
        if (
            item.get("source") != "shadow_dispatch"
            or item.get("verdict") != "completed"
        ):
            continue
        metadata = item.get("metadata")
        meta = metadata if isinstance(metadata, dict) else {}
        outcome_model = meta.get("shadow_model") or item.get("target_ref")
        if outcome_model != model:
            continue
        if meta.get("response_sha256") == output_digest:
            chosen = meta
            break
        if fallback is None:
            fallback = meta
    meta = chosen if chosen is not None else fallback
    if meta is None:
        return None, "missing_answer"
    if meta.get("response_excerpt_truncated") == "true":
        return None, "truncated"
    excerpt = meta.get("response_excerpt")
    return (excerpt if isinstance(excerpt, str) else None), None


def _resolve_case_id(
    replay: dict[str, Any],
    replay_id: str,
    request_id: str | None,
    cases: dict[str, dict[str, Any]],
    cases_by_prompt: dict[str, str | None],
    request_cases: dict[str, str] | None,
) -> str | None:
    if request_cases is not None:
        return request_cases.get(request_id) if request_id else None
    if request_id and request_id in cases:
        return request_id
    prompt = replay.get("prompt")
    if (
        isinstance(prompt, str)
        and prompt
        and not replay.get("prompt_truncated")
        and prompt in cases_by_prompt
    ):
        matched = cases_by_prompt[prompt]
        if matched is None:
            raise ContractError(
                f"replay {replay_id!r} matches multiple cases by prompt; pass --case-map"
            )
        return matched
    return None


def import_shadow_bank(
    manifest_path: str | Path,
    replay_path: str | Path,
    cases_path: str | Path,
    output: str | Path,
    *,
    case_map_path: str | Path | None = None,
    split: str | None = None,
) -> dict[str, Any]:
    """Grade captured primary and shadow answers into an offline answer bank."""
    if split is not None:
        check_runnable_split(split)
    manifest = _read_json_object(manifest_path, "manifest")
    if manifest.get("version") != SHADOW_DATASET_VERSION:
        raise ContractError(f"expected a {SHADOW_DATASET_VERSION} manifest")
    examples = manifest.get("examples")
    if not isinstance(examples, list):
        raise ContractError("manifest examples must be a list")

    request_cases = _load_case_map(case_map_path)
    cases = _index_jsonl(cases_path, "case_id", "cases")
    cases_by_prompt = _prompt_index(cases)
    replays = _index_jsonl(replay_path, "id", "replays")
    entries: dict[tuple[str, str], BankEntry] = {}
    replay_ids_by_key: dict[tuple[str, str], list[str]] = {}
    excluded: Counter[str] = Counter()

    for index, example in enumerate(examples):
        where = f"manifest.examples[{index}]"
        if not isinstance(example, dict):
            raise ContractError(f"{where} must be an object")
        example_split = example.get("split")
        if example_split == "frozen_test":
            raise ContractError(
                f"{where}: frozen_test examples are quarantined from answer-bank import"
            )
        if split is not None and example_split != split:
            excluded["other_split"] += 1
            continue

        lineage = example.get("lineage")
        if not isinstance(lineage, dict):
            raise ContractError(f"{where}.lineage must be an object")
        replay_id = lineage.get("replay_id")
        if not isinstance(replay_id, str) or not replay_id:
            raise ContractError(f"{where}.lineage.replay_id must be a non-empty string")
        raw_req_id = lineage.get("request_id")
        request_id = raw_req_id if isinstance(raw_req_id, str) and raw_req_id else None
        primary_arm = _require_arm(example.get("primary"), f"{where}.primary")
        raw_shadows = example.get("shadows")
        if not isinstance(raw_shadows, list):
            raise ContractError(f"{where}.shadows must be a list")
        shadow_arms = [
            _require_arm(arm, f"{where}.shadows[{arm_idx}]")
            for arm_idx, arm in enumerate(raw_shadows)
        ]

        replay = replays.get(replay_id)
        if replay is None or (
            request_id is not None and replay.get("request_id") != request_id
        ):
            excluded["missing_replay"] += 1
            continue

        case_id = _resolve_case_id(
            replay, replay_id, request_id, cases, cases_by_prompt, request_cases
        )
        if case_id is None or case_id not in cases:
            excluded["unmapped_case"] += 1
            continue

        case = cases[case_id]
        case_prompt = case.get("prompt")
        replay_prompt = replay.get("prompt")
        if (
            isinstance(case_prompt, str)
            and case_prompt
            and isinstance(replay_prompt, str)
            and replay_prompt
            and not replay.get("prompt_truncated")
            and replay_prompt != case_prompt
        ):
            raise ContractError(
                f"replay {replay_id!r} prompt does not match case {case_id!r}"
            )

        outcomes = replay.get("outcomes")
        outcome_list = outcomes if isinstance(outcomes, list) else []
        candidates = [
            (primary_arm[0], primary_arm[1], _primary_text(replay, primary_arm[0])),
            *(
                (model, arm_digest, _shadow_text(outcome_list, model, arm_digest))
                for model, arm_digest in shadow_arms
            ),
        ]
        for model, expected_digest, (answer, reason) in candidates:
            if reason or not isinstance(answer, str) or not answer:
                excluded[reason or "missing_answer"] += 1
                continue
            digest = hashlib.sha256(answer.encode("utf-8")).hexdigest()
            if digest != expected_digest:
                excluded["digest_mismatch"] += 1
                continue
            answer_ok = grade(answer, case)
            if answer_ok is None:
                excluded["ungraded"] += 1
                continue
            key = (case_id, model)
            entry = BankEntry(case_id, model, answer, answer_ok)
            if entries.setdefault(key, entry) != entry:
                raise ContractError(
                    f"conflicting answers for case {case_id!r}, model {model!r}"
                )
            seen_replays = replay_ids_by_key.setdefault(key, [])
            if replay_id not in seen_replays:
                seen_replays.append(replay_id)

    sorted_keys = sorted(entries)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as directory:
        write_bank(
            [entries[key] for key in sorted_keys], Path(directory) / "bank.jsonl"
        ).replace(target)
    sources = [
        {
            "case_id": case_id,
            "model": model,
            "output_digest": hashlib.sha256(
                entries[(case_id, model)].answer.encode("utf-8")
            ).hexdigest(),
            "replay_ids": replay_ids_by_key[(case_id, model)],
        }
        for case_id, model in sorted_keys
    ]
    return {
        "entries": len(entries),
        "excluded": dict(excluded),
        "sources": sources,
        "manifest_digest": manifest.get("digest"),
        "output": str(target),
    }
