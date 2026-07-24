"""Safely merge retry case records into a complete agentic run report.

The base and retry JSONL files are never modified. Retry records replace matching
case IDs, while their attempt histories are appended to the original attempts.
The standard ``runs.jsonl``, ``summary.json`` and ``summary.md`` are regenerated
through the production runner report API.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

from evals.agentic.cases import CASES
from evals.agentic.runner import write_report
from evals.agentic.schema import (
    AgenticCase,
    CheckResult,
    EvalAttempt,
    EvalRun,
    EvalScore,
    ToolEvent,
)


class MergeValidationError(ValueError):
    """Input artifacts do not describe one compatible evaluation run."""


def _read_unique(path: Path) -> tuple[list[str], dict[str, dict[str, Any]]]:
    order: list[str] = []
    records: dict[str, dict[str, Any]] = {}
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise MergeValidationError(f"{path}: invalid JSON line {line_no}: {exc}") from exc
        case_id = record.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            raise MergeValidationError(f"{path}: missing case_id at line {line_no}")
        if case_id in records:
            raise MergeValidationError(f"{path}: duplicate case_id {case_id!r}")
        order.append(case_id)
        records[case_id] = record
    if not records:
        raise MergeValidationError(f"{path}: no records")
    return order, records


def _event(data: dict[str, Any]) -> ToolEvent:
    return ToolEvent(
        name=str(data.get("name", "")),
        args=dict(data.get("args", {})),
        error=data.get("error"),
        latency_ms=data.get("latency_ms"),
        run_id=data.get("run_id"),
        parent_run_id=data.get("parent_run_id"),
        output_hash=data.get("output_hash"),
        output_preview=str(data.get("output_preview", "")),
        turn_index=data.get("turn_index"),
    )


def _attempt(data: dict[str, Any]) -> EvalAttempt:
    return EvalAttempt(
        attempt=int(data.get("attempt", 1)),
        assistant_answers=list(data.get("assistant_answers", [])),
        final_answer=str(data.get("final_answer", "")),
        tool_events=[_event(event) for event in data.get("tool_trace", [])],
        observed_citations=list(data.get("observed_citation_keys", [])),
        latency_ms=float(data.get("latency_ms", 0) or 0),
        usage_by_model=dict(data.get("usage_by_model", {})),
        error=data.get("error"),
        error_type=data.get("error_type"),
        error_status_code=data.get("error_status_code"),
        retryable_error=bool(data.get("retryable_error", False)),
        fatal_error=bool(data.get("fatal_error", False)),
    )


def _attempts(record: dict[str, Any]) -> list[EvalAttempt]:
    return [_attempt(value) for value in (record.get("attempts") or [record])]


def _run(record: dict[str, Any], attempts: list[EvalAttempt] | None = None) -> EvalRun:
    history = attempts or _attempts(record)
    selected = history[-1]
    return EvalRun(
        case_id=str(record["case_id"]),
        model=str(record["model"]),
        corpus_version=str(record["corpus_version"]),
        assistant_answers=list(record.get("assistant_answers", selected.assistant_answers)),
        final_answer=str(record.get("final_answer", selected.final_answer)),
        tool_events=[_event(event) for event in record.get("tool_trace", [])],
        observed_citations=list(record.get("observed_citation_keys", [])),
        latency_ms=float(record.get("latency_ms", selected.latency_ms) or 0),
        usage_by_model=dict(record.get("usage_by_model", selected.usage_by_model)),
        error=record.get("error"),
        attempt=history[-1].attempt,
        attempt_history=history,
        error_type=record.get("error_type"),
        error_status_code=record.get("error_status_code"),
        retryable_error=bool(record.get("retryable_error", False)),
        fatal_error=bool(record.get("fatal_error", False)),
    )


def _score(record: dict[str, Any]) -> EvalScore:
    data = record.get("score")
    if not isinstance(data, dict):
        raise MergeValidationError(f"case {record.get('case_id')!r} has no score")
    return EvalScore(
        case_id=str(data.get("case_id", record["case_id"])),
        passed=bool(data.get("passed", False)),
        total=float(data.get("total", 0)),
        dimensions=dict(data.get("dimensions", {})),
        checks=[CheckResult(**check) for check in data.get("checks", [])],
        failure_reasons=list(data.get("failure_reasons", [])),
    )


def merge_run_reports(
    base_runs: Path,
    retry_runs: Path,
    output_dir: Path,
    *,
    cases: Iterable[AgenticCase] = CASES,
) -> dict[str, Any]:
    """Validate, merge retry records, and create a new standard report."""
    base_runs, retry_runs = base_runs.resolve(), retry_runs.resolve()
    if not base_runs.is_file() or not retry_runs.is_file():
        raise FileNotFoundError("base and retry runs.jsonl must both exist")
    if base_runs == retry_runs:
        raise MergeValidationError("base and retry files must differ")
    order, base = _read_unique(base_runs)
    _, retry = _read_unique(retry_runs)
    case_list = list(cases)
    case_map = {case.id: case for case in case_list}
    expected_ids = set(case_map)
    base_ids, retry_ids = set(base), set(retry)
    missing = expected_ids - base_ids
    unexpected = base_ids - expected_ids
    if missing or unexpected:
        raise MergeValidationError(
            f"base case IDs mismatch: missing={sorted(missing)}, unexpected={sorted(unexpected)}"
        )
    if not retry_ids <= base_ids:
        raise MergeValidationError(
            f"retry contains case IDs absent from base: {sorted(retry_ids - base_ids)}"
        )

    all_records = list(base.values()) + list(retry.values())
    corpora = {record.get("corpus_version") for record in all_records}
    models = {record.get("model") for record in all_records}
    if len(corpora) != 1 or None in corpora:
        raise MergeValidationError(f"corpus mismatch: {sorted(map(str, corpora))}")
    if len(models) != 1 or None in models:
        raise MergeValidationError(f"model mismatch: {sorted(map(str, models))}")
    for case_id, record in {**base, **retry}.items():
        if "user_turns" in record and tuple(record["user_turns"]) != case_map[case_id].user_turns:
            raise MergeValidationError(f"user turns changed for case {case_id!r}")

    # Complete validation before creating any output path.
    output_dir = output_dir.resolve()
    if output_dir.exists():
        raise FileExistsError(f"refusing to overwrite output directory: {output_dir}")
    if output_dir in (base_runs.parent, retry_runs.parent):
        raise MergeValidationError("output directory must not be an input report directory")

    results = []
    for case_id in order:
        record = retry.get(case_id, base[case_id])
        if case_id in retry:
            combined = _attempts(base[case_id]) + _attempts(retry[case_id])
            combined = [replace(attempt, attempt=index) for index, attempt in enumerate(combined, 1)]
            run = _run(record, combined)
        else:
            run = _run(record)
        results.append((case_map[case_id], run, _score(record)))

    output_dir.mkdir(parents=True, exist_ok=False)
    summary = write_report(
        results,
        output_dir,
        model=next(iter(models)),
        expected_cases=len(case_list),
        case_set=case_list,
    )
    manifest = {
        "artifact_kind": "merged_agentic_run",
        "base_runs": str(base_runs),
        "base_sha256": "sha256:" + hashlib.sha256(base_runs.read_bytes()).hexdigest(),
        "retry_runs": str(retry_runs),
        "retry_sha256": "sha256:" + hashlib.sha256(retry_runs.read_bytes()).hexdigest(),
        "replaced_case_ids": sorted(retry_ids),
        "attempt_history_policy": "base attempts followed by retry attempts, renumbered",
        "cases": len(results),
    }
    (output_dir / "merge-manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return summary


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--retry", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    return parser.parse_args()


def main() -> int:
    args = _args()
    summary = merge_run_reports(args.base, args.retry, args.out)
    print(f"merged report: {args.out}")
    print(f"pass: {summary['passed']}/{summary['selected_cases']} ({summary['pass_rate']:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
