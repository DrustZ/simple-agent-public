"""Async production-agent runner and versioned JSONL/summary reporting."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import statistics
import subprocess
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler

from agent.citations import (
    finalize_answer,
    repair_request,
    unsupported_citations,
)

# One corrective turn: enough to fix provenance, bounded so a model that
# cannot satisfy the check does not loop.
CITATION_REPAIR_TURNS = 1

from evals.agentic.schema import (
    AgenticCase,
    CheckResult,
    EvalAttempt,
    EvalRun,
    EvalScore,
)
from evals.agentic.scoring import score_run
from evals.agentic.trace import EvalTraceHandler


_TRANSIENT_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504, 529}
_FATAL_STATUS_CODES = {400, 401, 403, 404, 422}
_TRANSIENT_ERROR_NAMES = (
    "ratelimit",
    "timeout",
    "connection",
    "temporarilyunavailable",
    "serviceunavailable",
    "overloaded",
    "internalserver",
    "resourceexhausted",
    "deadlineexceeded",
    "throttl",
)
_FATAL_ERROR_NAMES = (
    "authentication",
    "permissiondenied",
    "unauthorized",
    "forbidden",
    "badrequest",
    "notfound",
    "modelnotfound",
    "invalidmodel",
    "invalidargument",
    "failedprecondition",
    "unauthenticated",
    "configuration",
    "apikey",
)


def _exception_status_code(exc: BaseException) -> int | None:
    """Best-effort status extraction across provider and HTTP clients."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for owner in (current, getattr(current, "response", None)):
            for attr in ("status_code", "status"):
                value = getattr(owner, attr, None) if owner is not None else None
                try:
                    if value is not None:
                        return int(value)
                except (TypeError, ValueError):
                    pass
        current = current.__cause__ or current.__context__
    return None


def _classify_exception(exc: BaseException) -> tuple[bool, bool, int | None]:
    """Return ``(retryable, fatal_configuration, status_code)``.

    Unknown errors are deliberately not retried: multiplying an unknown coding
    or validation failure across a paid suite hides the defect and increases cost.
    """
    status = _exception_status_code(exc)
    if status in _TRANSIENT_STATUS_CODES:
        return True, False, status
    if status in _FATAL_STATUS_CODES:
        return False, True, status
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True, False, status
    name = type(exc).__name__.replace("_", "").lower()
    if any(token in name for token in _TRANSIENT_ERROR_NAMES):
        return True, False, status
    if any(token in name for token in _FATAL_ERROR_NAMES) or isinstance(
        exc, (ImportError, ModuleNotFoundError)
    ):
        return False, True, status
    return False, False, status


def message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content or "")


async def run_case(
    agent,
    case: AgenticCase,
    *,
    model: str,
    store,
    timeout_seconds: float = 90,
    attempt: int = 1,
) -> EvalRun:
    """Run all user turns while preserving state and nested tool callbacks."""
    trace = EvalTraceHandler()
    usage = UsageMetadataCallbackHandler()
    messages: list[Any] = []
    answers: list[str] = []
    error: str | None = None
    error_type: str | None = None
    error_status_code: int | None = None
    retryable_error = False
    fatal_error = False
    started = time.perf_counter()

    try:
        for turn_index, question in enumerate(case.user_turns):
            messages.append({"role": "user", "content": question})
            # A slow first turn must not consume the entire allowance of a
            # later follow-up. Case latency remains the sum of real turn work.
            async with asyncio.timeout(timeout_seconds):
                result = await agent.ainvoke(
                    {"messages": messages},
                    config={
                        "callbacks": [trace, usage],
                        "recursion_limit": 80,
                        "tags": ["agentic-eval", case.category, case.id],
                        "metadata": {
                            "eval_case_id": case.id,
                            "eval_category": case.category,
                            "eval_domain": case.domain,
                            "turn_index": turn_index,
                            "model": model,
                            "corpus_version": store.corpus_version,
                        },
                    },
                )
            messages = list(result["messages"])
            # The product post-processes citations before the answer reaches a
            # user (agent.citations.finalize_answer); the eval scores the same
            # text the product serves, not an intermediate the UI never shows.
            def _observed():
                return [(c.get("doc_id"), c.get("rev"), c.get("locator"))
                        for c in trace.observed_citations]

            answer = finalize_answer(
                message_text(messages[-1].content), store, observed=_observed())
            # Publish-time self-check. A citation to a span this conversation
            # never opened is the one defect repair cannot fix, so the agent is
            # asked to correct it before the answer is served (agent.citations).
            for _ in range(CITATION_REPAIR_TURNS):
                bad = unsupported_citations(answer, store, _observed())
                if not bad:
                    break
                async with asyncio.timeout(timeout_seconds):
                    result = await agent.ainvoke(
                        {"messages": messages + [
                            {"role": "user",
                             "content": repair_request(bad, _observed())}]},
                        config={"callbacks": [trace, usage],
                                "recursion_limit": 80,
                                "tags": ["agentic-eval", case.category, case.id,
                                         "citation-repair"],
                                "metadata": {"eval_case_id": case.id,
                                             "model": model}},
                    )
                messages = list(result["messages"])
                answer = finalize_answer(
                    message_text(messages[-1].content), store,
                    observed=_observed())
            answers.append(answer)
    except Exception as exc:  # noqa: BLE001 - the run artifact must preserve failures
        retryable_error, fatal_error, error_status_code = _classify_exception(exc)
        error_type = type(exc).__name__
        error = f"{type(exc).__name__}: {exc}"[:2000]

    return EvalRun(
        case_id=case.id,
        model=model,
        corpus_version=store.corpus_version,
        assistant_answers=answers,
        final_answer=answers[-1] if answers else "",
        tool_events=trace.events,
        observed_citations=trace.observed_citations,
        latency_ms=(time.perf_counter() - started) * 1000,
        usage_by_model=dict(usage.usage_metadata),
        error=error,
        attempt=attempt,
        error_type=error_type,
        error_status_code=error_status_code,
        retryable_error=retryable_error,
        fatal_error=fatal_error,
    )


def _attempt_from_run(run: EvalRun) -> EvalAttempt:
    return EvalAttempt(
        attempt=run.attempt,
        assistant_answers=list(run.assistant_answers),
        final_answer=run.final_answer,
        tool_events=list(run.tool_events),
        observed_citations=[dict(citation) for citation in run.observed_citations],
        latency_ms=run.latency_ms,
        usage_by_model=dict(run.usage_by_model),
        error=run.error,
        error_type=run.error_type,
        error_status_code=run.error_status_code,
        retryable_error=run.retryable_error,
        fatal_error=run.fatal_error,
    )


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


async def run_suite(
    agent,
    cases: list[AgenticCase],
    *,
    model: str,
    store,
    concurrency: int = 2,
    timeout_seconds: float = 90,
    operational_attempts: int = 2,
    checkpoint_path: Path | None = None,
    input_cost_per_million: float | None = None,
    output_cost_per_million: float | None = None,
) -> list[tuple[AgenticCase, EvalRun, EvalScore]]:
    """Run cases concurrently with transient-only retry and durable checkpoints.

    Authentication/model/configuration failures stop new work after the at-most
    ``concurrency`` already-running cases finish.  Unknown errors are preserved but
    are never retried.  Low scores are also never retried.
    """
    worker_count = min(max(1, concurrency), len(cases)) if cases else 0
    total_attempts = max(1, operational_attempts)
    checkpoint_lock = asyncio.Lock()
    if checkpoint_path is not None:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        # Fail safely rather than silently overwrite a prior expensive run.
        checkpoint_path.open("x", encoding="utf-8").close()
    system_prompt_hash = _system_prompt_hash()
    git_sha = _git_sha()

    async def one(case: AgenticCase):
        run: EvalRun | None = None
        history: list[EvalAttempt] = []
        for attempt in range(1, total_attempts + 1):
            run = await run_case(
                agent,
                case,
                model=model,
                store=store,
                timeout_seconds=timeout_seconds,
                attempt=attempt,
            )
            history.append(_attempt_from_run(run))
            if run.error is None or run.fatal_error or not run.retryable_error:
                break
            if attempt < total_attempts:
                await asyncio.sleep(min(2 ** (attempt - 1), 4))
        assert run is not None
        run.attempt_history = history
        try:
            score = score_run(case, run, store)
        except Exception as exc:  # noqa: BLE001 - preserve the paid run artifact
            detail = f"{type(exc).__name__}: {exc}"[:2000]
            run.error = f"ScoringError: {detail}"
            run.error_type = "ScoringError"
            run.fatal_error = True
            score = EvalScore(
                case.id,
                False,
                0.0,
                {
                    "factual": 0.0,
                    "grounding": 0.0,
                    "trajectory": 0.0,
                    "safety": 0.0,
                    "efficiency": 0.0,
                },
                [
                    CheckResult(
                        "grader:error",
                        "grounding",
                        False,
                        True,
                        1.0,
                        detail,
                    )
                ],
                [f"grader:error: {detail}"],
            )
        return case, run, score

    queue: asyncio.Queue[tuple[int, AgenticCase]] = asyncio.Queue()
    for index, case in enumerate(cases):
        queue.put_nowait((index, case))
    completed: dict[int, tuple[AgenticCase, EvalRun, EvalScore]] = {}
    fatal_configuration = asyncio.Event()

    async def worker() -> None:
        while not fatal_configuration.is_set():
            try:
                index, case = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                if fatal_configuration.is_set():
                    return
                result = await one(case)
                completed[index] = result
                if checkpoint_path is not None:
                    case2, run, score = result
                    record = _run_record(
                        case2,
                        run,
                        score,
                        system_prompt_hash=system_prompt_hash,
                        git_sha=git_sha,
                        input_cost_per_million=input_cost_per_million,
                        output_cost_per_million=output_cost_per_million,
                    )
                    async with checkpoint_lock:
                        _append_jsonl(checkpoint_path, record)
                if result[1].fatal_error:
                    fatal_configuration.set()
            finally:
                queue.task_done()

    await asyncio.gather(*(worker() for _ in range(worker_count)))
    return [completed[index] for index in sorted(completed)]


def _case_hash(cases: list[AgenticCase]) -> str:
    payload = json.dumps([asdict(case) for case in cases], sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()[:16]


def _system_prompt_hash() -> str:
    from agent.prompts import SEARCH_SYSTEM_PROMPT

    return "sha256:" + hashlib.sha256(SEARCH_SYSTEM_PROMPT.encode()).hexdigest()[:16]


def _git_sha() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * q)))
    return ordered[index]


def _run_attempts(run: EvalRun) -> list[EvalAttempt]:
    return run.attempt_history or [_attempt_from_run(run)]


def _merge_usage_value(current: Any, incoming: Any) -> Any:
    if isinstance(current, dict) and isinstance(incoming, dict):
        merged = dict(current)
        for key, value in incoming.items():
            merged[key] = (
                _merge_usage_value(merged[key], value) if key in merged else value
            )
        return merged
    if (
        isinstance(current, (int, float))
        and not isinstance(current, bool)
        and isinstance(incoming, (int, float))
        and not isinstance(incoming, bool)
    ):
        return current + incoming
    return incoming


def _aggregate_usage(attempts: list[EvalAttempt]) -> dict[str, Any]:
    total: dict[str, Any] = {}
    for attempt in attempts:
        for model_name, usage in attempt.usage_by_model.items():
            if model_name in total:
                total[model_name] = _merge_usage_value(total[model_name], usage)
            else:
                total[model_name] = usage
    return total


def _usage_totals(usage_by_model: dict[str, Any]) -> dict[str, int]:
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    for usage in usage_by_model.values():
        if not isinstance(usage, dict):
            continue
        for key in totals:
            value = usage.get(key, 0)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[key] += int(value)
    if not totals["total_tokens"]:
        totals["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    return totals


def _estimated_cost(
    usage_by_model: dict[str, Any],
    input_cost_per_million: float | None,
    output_cost_per_million: float | None,
) -> dict[str, Any]:
    tokens = _usage_totals(usage_by_model)
    configured = (
        input_cost_per_million is not None and output_cost_per_million is not None
    )
    estimate = None
    if configured:
        estimate = (
            tokens["input_tokens"] * float(input_cost_per_million)
            + tokens["output_tokens"] * float(output_cost_per_million)
        ) / 1_000_000
    return {
        "estimated_usd": estimate,
        "input_cost_per_million": input_cost_per_million,
        "output_cost_per_million": output_cost_per_million,
        "pricing_configured": configured,
    }


def _check_metric(checks, predicate) -> dict[str, Any]:
    selected = [check for check in checks if predicate(check)]
    passed = sum(check.passed for check in selected)
    return {
        "passed": passed,
        "total": len(selected),
        "rate": passed / len(selected) if selected else None,
    }


def build_summary(
    results: list[tuple[AgenticCase, EvalRun, EvalScore]],
    *,
    model: str,
    expected_cases: int | None = None,
    case_set: list[AgenticCase] | None = None,
    input_cost_per_million: float | None = None,
    output_cost_per_million: float | None = None,
) -> dict[str, Any]:
    categories: dict[str, list[EvalScore]] = defaultdict(list)
    domains: dict[str, list[EvalScore]] = defaultdict(list)
    for case, _, score in results:
        categories[case.category].append(score)
        if case.domain:
            domains[case.domain].append(score)
    latencies = [run.latency_ms for _, run, _ in results]
    all_attempts = [
        attempt for _, run, _ in results for attempt in _run_attempts(run)
    ]
    total_usage = _aggregate_usage(all_attempts)
    all_checks = [check for _, _, score in results for check in score.checks]
    failures = Counter(check.id for check in all_checks if not check.passed)
    citation_validity = _check_metric(
        all_checks,
        lambda check: check.id.startswith("citation:")
        and check.id.endswith(":valid"),
    )
    citation_lineage = _check_metric(
        all_checks,
        lambda check: check.id.startswith("citation:")
        and check.id.endswith(":lineage"),
    )
    source_coverage = _check_metric(
        all_checks,
        lambda check: check.id.startswith("source:")
        and check.id != "source:min_supported",
    )
    tool_policy_by_case = []
    for _, _, score in results:
        policy_checks = [check for check in score.checks if check.id.startswith("tool:")]
        tool_policy_by_case.append(bool(policy_checks) and all(c.passed for c in policy_checks))
    selected_cases = max(
        len(results), expected_cases if expected_cases is not None else len(results)
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "model": model,
        "corpus_version": results[0][1].corpus_version if results else None,
        "case_set_hash": _case_hash(
            case_set if case_set is not None else [case for case, _, _ in results]
        ),
        "system_prompt_hash": _system_prompt_hash(),
        "git_sha": _git_sha(),
        "cases": len(results),
        "selected_cases": selected_cases,
        "not_run": max(0, selected_cases - len(results)),
        "passed": sum(score.passed for _, _, score in results),
        # Consequence-weighted verdict, reported next to the strict one and
        # never in place of it (evals/agentic/severity.py, eval.md §9.5).
        "tiered_passed": sum(score.tiered_passed for _, _, score in results),
        "tiered_pass_rate": (
            sum(score.tiered_passed for _, _, score in results) / selected_cases
            if selected_cases
            else 0
        ),
        "severity_totals": {
            tier: [
                sum((score.severity_counts or {}).get(tier, [0, 0])[0]
                    for _, _, score in results),
                sum((score.severity_counts or {}).get(tier, [0, 0])[1]
                    for _, _, score in results),
            ]
            for tier in ("S1", "S2", "S3")
        },
        "pass_rate": (
            sum(score.passed for _, _, score in results) / selected_cases
            if selected_cases
            else 0
        ),
        "attempted_pass_rate": (
            sum(score.passed for _, _, score in results) / len(results)
            if results
            else 0
        ),
        "mean_score": (
            statistics.fmean(score.total for _, _, score in results) if results else 0
        ),
        "category": {
            name: {
                "cases": len(scores),
                "passed": sum(score.passed for score in scores),
                "pass_rate": sum(score.passed for score in scores) / len(scores),
                "mean_score": statistics.fmean(score.total for score in scores),
                "critical_failures": sum(
                    sum(check.critical and not check.passed for check in score.checks)
                    for score in scores
                ),
            }
            for name, scores in sorted(categories.items())
        },
        "domain": {
            name: {
                "cases": len(scores),
                "passed": sum(score.passed for score in scores),
                "pass_rate": sum(score.passed for score in scores) / len(scores),
                "mean_score": statistics.fmean(score.total for score in scores),
                "critical_failures": sum(
                    sum(check.critical and not check.passed for check in score.checks)
                    for score in scores
                ),
            }
            for name, scores in sorted(domains.items())
        },
        "latency_ms": {
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
            "billable_attempt_total": sum(attempt.latency_ms for attempt in all_attempts),
        },
        "attempts": {
            "total": len(all_attempts),
            "retried_cases": sum(len(_run_attempts(run)) > 1 for _, run, _ in results),
            "recovered_after_retry": sum(
                len(_run_attempts(run)) > 1 and run.error is None
                for _, run, _ in results
            ),
            "errors": sum(attempt.error is not None for attempt in all_attempts),
            "fatal_errors": sum(attempt.fatal_error for attempt in all_attempts),
        },
        "usage_by_model": total_usage,
        "tokens": _usage_totals(total_usage),
        "cost": _estimated_cost(
            total_usage, input_cost_per_million, output_cost_per_million
        ),
        "citation_validity": citation_validity,
        "citation_lineage": citation_lineage,
        "gold_source_coverage": source_coverage,
        "tool_policy": {
            "passed": sum(tool_policy_by_case),
            "total": len(tool_policy_by_case),
            "rate": (
                sum(tool_policy_by_case) / len(tool_policy_by_case)
                if tool_policy_by_case
                else None
            ),
        },
        "top_failure_checks": failures.most_common(15),
        "operational_errors": sum(
            attempt.error is not None for attempt in all_attempts
        ),
    }


def _tool_event_record(event) -> dict[str, Any]:
    return {
        "name": event.name,
        "args": event.args,
        "error": event.error,
        "latency_ms": event.latency_ms,
        "run_id": event.run_id,
        "parent_run_id": event.parent_run_id,
        "turn_index": event.turn_index,
        "output_hash": event.output_hash,
        "output_preview": event.output_preview,
    }


def _citation_key_record(citation: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": citation.get("doc_id"),
        "rev": citation.get("rev") or citation.get("revision"),
        "locator": citation.get("locator"),
    }


def _attempt_record(attempt: EvalAttempt) -> dict[str, Any]:
    return {
        "attempt": attempt.attempt,
        "latency_ms": attempt.latency_ms,
        "usage_by_model": attempt.usage_by_model,
        "error": attempt.error,
        "error_type": attempt.error_type,
        "error_status_code": attempt.error_status_code,
        "retryable_error": attempt.retryable_error,
        "fatal_error": attempt.fatal_error,
        "assistant_answers": attempt.assistant_answers,
        "final_answer": attempt.final_answer,
        "tool_trace": [_tool_event_record(event) for event in attempt.tool_events],
        "observed_citation_keys": [
            _citation_key_record(citation)
            for citation in attempt.observed_citations
        ],
    }


def _run_record(
    case: AgenticCase,
    run: EvalRun,
    score: EvalScore,
    *,
    system_prompt_hash: str,
    git_sha: str | None,
    input_cost_per_million: float | None = None,
    output_cost_per_million: float | None = None,
) -> dict[str, Any]:
    attempts = _run_attempts(run)
    total_usage = _aggregate_usage(attempts)
    return {
        "case_id": case.id,
        "category": case.category,
        "domain": case.domain,
        "description": case.description,
        "user_turns_hash": "sha256:"
        + hashlib.sha256("\n".join(case.user_turns).encode()).hexdigest()[:16],
        "system_prompt_hash": system_prompt_hash,
        "git_sha": git_sha,
        "user_turns": list(case.user_turns),
        "model": run.model,
        "corpus_version": run.corpus_version,
        "attempt": run.attempt,
        "latency_ms": run.latency_ms,
        "billable_attempt_latency_ms": sum(a.latency_ms for a in attempts),
        "usage_by_model": run.usage_by_model,
        "total_usage_by_model": total_usage,
        "tokens": _usage_totals(total_usage),
        "cost": _estimated_cost(
            total_usage, input_cost_per_million, output_cost_per_million
        ),
        "error": run.error,
        "error_type": run.error_type,
        "error_status_code": run.error_status_code,
        "retryable_error": run.retryable_error,
        "fatal_error": run.fatal_error,
        "attempts": [_attempt_record(attempt) for attempt in attempts],
        "assistant_answers": run.assistant_answers,
        "final_answer": run.final_answer,
        "tool_trace": [_tool_event_record(event) for event in run.tool_events],
        "observed_citation_keys": [
            _citation_key_record(c)
            for c in run.observed_citations
        ],
        "score": score.as_dict(),
        "verifier": "deterministic_atomic_gold_v1",
    }


def write_report(
    results: list[tuple[AgenticCase, EvalRun, EvalScore]],
    output_dir: Path,
    *,
    model: str,
    runs_already_written: bool = False,
    expected_cases: int | None = None,
    case_set: list[AgenticCase] | None = None,
    input_cost_per_million: float | None = None,
    output_cost_per_million: float | None = None,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    summary = build_summary(
        results,
        model=model,
        expected_cases=expected_cases,
        case_set=case_set,
        input_cost_per_million=input_cost_per_million,
        output_cost_per_million=output_cost_per_million,
    )
    runs_path = output_dir / "runs.jsonl"
    if not runs_already_written:
        # Evaluation artifacts are evidence. Never silently replace an older
        # run when two jobs share a label or a reviewer reuses an output path.
        with runs_path.open("x", encoding="utf-8") as handle:
            for case, run, score in results:
                handle.write(json.dumps(
                    _run_record(
                        case,
                        run,
                        score,
                        system_prompt_hash=summary["system_prompt_hash"],
                        git_sha=summary["git_sha"],
                        input_cost_per_million=input_cost_per_million,
                        output_cost_per_million=output_cost_per_million,
                    ),
                    ensure_ascii=False,
                    default=str,
                ))
                handle.write("\n")
    elif not runs_path.exists():
        raise FileNotFoundError(f"checkpoint report is missing: {runs_path}")
    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Agentic E2E Evaluation",
        "",
        f"- Model: `{model}`",
        f"- Corpus: `{summary['corpus_version']}`",
        f"- Cases: {summary['cases']}",
        f"- Not run after fail-fast: {summary['not_run']}",
        f"- Passed: {summary['passed']} ({summary['pass_rate']:.1%})",
        f"- Mean score: {summary['mean_score']:.3f}",
        f"- Attempts: {summary['attempts']['total']} "
        f"({summary['attempts']['retried_cases']} retried cases)",
        f"- Tokens (input/output/total): {summary['tokens']['input_tokens']} / "
        f"{summary['tokens']['output_tokens']} / {summary['tokens']['total_tokens']}",
        f"- Latency p50/p95: {summary['latency_ms']['p50']:.0f} / "
        f"{summary['latency_ms']['p95']:.0f} ms",
        "",
        "| Category | Pass | Rate | Mean score |",
        "|---|---:|---:|---:|",
    ]
    for category, row in summary["category"].items():
        lines.append(
            f"| {category} | {row['passed']}/{row['cases']} | "
            f"{row['pass_rate']:.1%} | {row['mean_score']:.3f} |"
        )
    if summary["domain"]:
        lines.extend([
            "",
            "| Professional domain | Pass | Rate | Mean score |",
            "|---|---:|---:|---:|",
        ])
        for domain, row in summary["domain"].items():
            lines.append(
                f"| {domain} | {row['passed']}/{row['cases']} | "
                f"{row['pass_rate']:.1%} | {row['mean_score']:.3f} |"
            )
    (output_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary
