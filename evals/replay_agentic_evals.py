"""Replay a saved agentic run against the current corpus, without model calls.

The source ``runs.jsonl`` remains immutable.  Recorded tool names, arguments,
order, turn IDs, and original error state are preserved; successful calls are
re-executed against the exact same corpus snapshot so citation lineage and the
current deterministic score can be regenerated after grader changes.

Example::

    uv run python -m evals.replay_agentic_evals \
      --runs evals/reports/my-run/runs.jsonl \
      --out evals/reports/my-run-rescored
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

from evals.agentic.cases import CASES
from evals.agentic.runner import build_summary
from evals.agentic.schema import AgenticCase, EvalAttempt, EvalRun, ToolEvent
from evals.agentic.scoring import score_run


REPLAY_VERSION = "deterministic_tool_replay_rescore_v1"


class ReplayValidationError(ValueError):
    """The saved artifact cannot be safely replayed."""


@dataclass
class _ReplayItem:
    line: int
    source: dict[str, Any]
    case: AgenticCase
    run: EvalRun
    score: Any
    attempts_audit: list[list[dict[str, Any]]]


def _walk_citations(value: Any):
    if isinstance(value, dict):
        if {"doc_id", "locator"} <= value.keys() and (
            "rev" in value or "revision" in value
        ):
            yield dict(value)
        for child in value.values():
            yield from _walk_citations(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_citations(child)


def _execute(store, name: str, args: dict[str, Any]) -> Any:
    """Mirror the five production corpus tools; never dispatch arbitrary code."""
    if name == "list_documents":
        return store.list(**args)
    if name == "search_corpus":
        return store.search(**args)
    if name == "read_passages":
        return store.read(**args)
    if name == "get_revision_history":
        return store.revision_history(**args)
    if name == "trace_references":
        mapped = dict(args)
        mapped["ref"] = mapped.pop("id")
        return store.trace(**mapped)
    raise ReplayValidationError(f"unsupported recorded tool: {name!r}")


def _replay_trace(
    trace: list[dict[str, Any]], store
) -> tuple[list[ToolEvent], list[dict[str, Any]], list[dict[str, Any]]]:
    events: list[ToolEvent] = []
    citations: list[dict[str, Any]] = []
    audits: list[dict[str, Any]] = []
    for index, saved in enumerate(trace):
        name = str(saved.get("name", ""))
        args = saved.get("args", {})
        if not isinstance(args, dict):
            raise ReplayValidationError(f"tool_trace[{index}].args must be an object")
        source_error = saved.get("error")
        started = time.perf_counter()
        output: Any = None
        replay_error: str | None = None
        try:
            output = _execute(store, name, dict(args))
            if isinstance(output, dict) and output.get("error"):
                replay_error = f"StructuredToolError: {output['error']}"[:1000]
        except ReplayValidationError:
            raise
        except Exception as exc:  # preserve a deterministic failed tool result
            replay_error = f"{type(exc).__name__}: {exc}"[:1000]
        elapsed = (time.perf_counter() - started) * 1000
        # An originally failed call must remain failed: a replay success was not
        # evidence the model actually observed.  New replay failures also count.
        effective_error = source_error or replay_error
        raw = json.dumps(output, ensure_ascii=False, default=str)
        event = ToolEvent(
            name=name,
            args=dict(args),
            output=output,
            error=effective_error,
            latency_ms=saved.get("latency_ms"),
            run_id=saved.get("run_id"),
            parent_run_id=saved.get("parent_run_id"),
            turn_index=saved.get("turn_index"),
            output_hash="sha256:" + hashlib.sha256(raw.encode()).hexdigest()[:16],
            output_preview=raw[:600],
        )
        events.append(event)
        if effective_error is None:
            citations.extend(_walk_citations(output))
        audits.append({
            "index": index,
            "name": name,
            "args": dict(args),
            "source_error": source_error,
            "replay_error": replay_error,
            "effective_error": effective_error,
            "source_output_hash": saved.get("output_hash"),
            "replay_output_hash": event.output_hash,
            "replay_latency_ms": elapsed,
        })
    return events, citations, audits


def _attempt(data: dict[str, Any], store):
    events, citations, audit = _replay_trace(data.get("tool_trace", []), store)
    return EvalAttempt(
        attempt=int(data.get("attempt", 1)),
        assistant_answers=list(data.get("assistant_answers", [])),
        final_answer=str(data.get("final_answer", "")),
        tool_events=events,
        observed_citations=citations,
        latency_ms=float(data.get("latency_ms", 0) or 0),
        usage_by_model=dict(data.get("usage_by_model", {})),
        error=data.get("error"),
        error_type=data.get("error_type"),
        error_status_code=data.get("error_status_code"),
        retryable_error=bool(data.get("retryable_error", False)),
        fatal_error=bool(data.get("fatal_error", False)),
    ), audit


def _load_and_validate(
    source: Path, store, cases: Iterable[AgenticCase]
) -> list[tuple[int, dict[str, Any], AgenticCase]]:
    case_map = {case.id: case for case in cases}
    parsed: list[tuple[int, dict[str, Any], AgenticCase]] = []
    seen: set[str] = set()
    for line_no, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReplayValidationError(f"invalid JSON at line {line_no}: {exc}") from exc
        case_id = record.get("case_id")
        if case_id in seen:
            raise ReplayValidationError(f"duplicate case_id {case_id!r}")
        seen.add(case_id)
        if record.get("corpus_version") != store.corpus_version:
            raise ReplayValidationError(
                f"corpus_version mismatch at line {line_no}: saved="
                f"{record.get('corpus_version')!r}, current={store.corpus_version!r}"
            )
        case = case_map.get(case_id)
        if case is None:
            raise ReplayValidationError(f"unknown current case_id {case_id!r}")
        if "user_turns" in record and tuple(record["user_turns"]) != case.user_turns:
            raise ReplayValidationError(f"user turns changed for case {case_id!r}")
        # Validate all tool names before executing any call (fail closed).
        traces = [record.get("tool_trace", [])]
        traces.extend(a.get("tool_trace", []) for a in record.get("attempts", []))
        allowed = {"list_documents", "search_corpus", "read_passages",
                   "get_revision_history", "trace_references"}
        for trace in traces:
            for event in trace:
                if event.get("name") not in allowed:
                    raise ReplayValidationError(
                        f"unsupported recorded tool: {event.get('name')!r}"
                    )
        parsed.append((line_no, record, case))
    if not parsed:
        raise ReplayValidationError("source runs.jsonl contains no records")
    return parsed


def replay_and_rescore(
    source_runs: Path,
    output_dir: Path,
    store,
    *,
    cases: Iterable[AgenticCase] = CASES,
) -> dict[str, Any]:
    """Replay, rescore, and write new ``rescored-*`` artifacts exclusively."""
    source_runs = source_runs.resolve()
    if not source_runs.is_file():
        raise FileNotFoundError(source_runs)
    parsed = _load_and_validate(source_runs, store, cases)  # before any tool call

    items: list[_ReplayItem] = []
    for line_no, source, case in parsed:
        attempt_data = source.get("attempts") or [source]
        replayed = [_attempt(data, store) for data in attempt_data]
        attempts = [pair[0] for pair in replayed]
        selected_no = int(source.get("attempt", attempts[-1].attempt))
        selected_index = next(
            (i for i, attempt in enumerate(attempts) if attempt.attempt == selected_no),
            len(attempts) - 1,
        )
        selected = attempts[selected_index]
        run = EvalRun(
            case_id=case.id,
            model=str(source.get("model", "unknown")),
            corpus_version=store.corpus_version,
            assistant_answers=list(source.get("assistant_answers", selected.assistant_answers)),
            final_answer=str(source.get("final_answer", selected.final_answer)),
            tool_events=selected.tool_events,
            observed_citations=selected.observed_citations,
            latency_ms=float(source.get("latency_ms", selected.latency_ms) or 0),
            usage_by_model=dict(source.get("usage_by_model", selected.usage_by_model)),
            error=source.get("error"),
            attempt=selected_no,
            attempt_history=attempts,
            error_type=source.get("error_type"),
            error_status_code=source.get("error_status_code"),
            retryable_error=bool(source.get("retryable_error", False)),
            fatal_error=bool(source.get("fatal_error", False)),
        )
        items.append(_ReplayItem(
            line_no, source, case, run, score_run(case, run, store),
            [pair[1] for pair in replayed],
        ))

    results = [(item.case, item.run, item.score) for item in items]
    models = sorted({item.run.model for item in items})
    summary = build_summary(
        results,
        model=models[0] if len(models) == 1 else "mixed-saved-models",
        expected_cases=len(items),
        case_set=[item.case for item in items],
    )
    old_passed = sum(bool(item.source.get("score", {}).get("passed")) for item in items)
    summary.update({
        "artifact_kind": "deterministic_replay_rescore",
        "replay_version": REPLAY_VERSION,
        "provider_calls": 0,
        "source_runs_jsonl": str(source_runs),
        "source_sha256": "sha256:" + hashlib.sha256(source_runs.read_bytes()).hexdigest(),
        "corpus_version_verified": store.corpus_version,
        "source_passed": old_passed,
        "pass_delta": summary["passed"] - old_passed,
        "notice": "Rescore of saved answers after deterministic tool replay; not a new model run.",
    })

    output_dir.mkdir(parents=True, exist_ok=True)
    runs_path = output_dir / "rescored-runs.jsonl"
    summary_path = output_dir / "rescored-summary.json"
    markdown_path = output_dir / "rescored-summary.md"
    for path in (runs_path, summary_path, markdown_path):
        if path.resolve() == source_runs or path.exists():
            raise FileExistsError(f"refusing to overwrite artifact: {path}")

    with runs_path.open("x", encoding="utf-8") as handle:
        for item in items:
            old_score = item.source.get("score") or {}
            old_total = old_score.get("total")
            handle.write(json.dumps({
                "artifact_kind": "deterministic_replay_rescore",
                "replay_version": REPLAY_VERSION,
                "provider_calls": 0,
                "source": {
                    "runs_jsonl": str(source_runs),
                    "line": item.line,
                    "verifier": item.source.get("verifier"),
                    "system_prompt_hash": item.source.get("system_prompt_hash"),
                },
                "case_id": item.case.id,
                "model": item.run.model,
                "corpus_version": item.run.corpus_version,
                "assistant_answers": item.run.assistant_answers,
                "final_answer": item.run.final_answer,
                "attempt": item.run.attempt,
                "attempts_replay": item.attempts_audit,
                "observed_citation_keys": [
                    {"doc_id": c.get("doc_id"),
                     "rev": c.get("rev") or c.get("revision"),
                     "locator": c.get("locator")}
                    for c in item.run.observed_citations
                ],
                "source_score": old_score,
                "rescored_score": item.score.as_dict(),
                "score_delta": (
                    item.score.total - float(old_total)
                    if isinstance(old_total, (int, float)) and not isinstance(old_total, bool)
                    else None
                ),
            }, ensure_ascii=False, default=str) + "\n")
    with summary_path.open("x", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2, default=str)
        handle.write("\n")
    lines = [
        "# Deterministic Replay Rescore (No Provider Calls)", "",
        "> This is a rescore of saved model answers, not a new model run.", "",
        f"- Source: `{source_runs}`",
        f"- Exact corpus version: `{store.corpus_version}`",
        f"- Replayed cases: {len(items)}",
        f"- Original pass count: {old_passed}",
        f"- Rescored pass count: {summary['passed']}",
        f"- Mean rescored score: {summary['mean_score']:.3f}",
        "- Provider calls: 0", "",
        "Recorded tool order/arguments and original error state were preserved; "
        "citation lineage was rebuilt only from successful current-corpus outputs.",
    ]
    with markdown_path.open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return summary


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    return parser.parse_args()


def main() -> int:
    args = _args()
    from agent.tools import get_store

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output = args.out or args.runs.parent / f"rescored-{stamp}"
    summary = replay_and_rescore(args.runs, output, get_store())
    print(f"rescored report: {output}")
    print(f"pass: {summary['passed']}/{summary['cases']}, mean={summary['mean_score']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
