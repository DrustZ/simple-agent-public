"""Deterministic tests for retries, callbacks, checkpoints, and aggregation."""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

from evals.agentic.runner import build_summary, run_suite, write_report
from evals.agentic.schema import (
    AgenticCase,
    AnswerCheck,
    CheckResult,
    EvalAttempt,
    EvalRun,
    EvalScore,
)
from evals.agentic.trace import EvalTraceHandler
from evals.run_agentic_evals import _positive_int


def _case(case_id: str) -> AgenticCase:
    return AgenticCase(
        id=case_id,
        category="runner_test",
        user_turns=("answer ok",),
        description="runner fixture",
        answer_checks=(
            AnswerCheck("answer", "all_patterns", "answer", patterns=(r"ok",)),
        ),
        observations=(),
    )


class _SequencedAgent:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def ainvoke(self, _input, config=None):
        del config
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return {"messages": [SimpleNamespace(content=outcome)]}


@pytest.mark.asyncio
async def test_transient_retry_keeps_every_attempt_and_checkpoints(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("evals.agentic.runner.asyncio.sleep", no_sleep)
    agent = _SequencedAgent([TimeoutError("temporary"), "ok"])
    store = SimpleNamespace(corpus_version="test-corpus")
    checkpoint = tmp_path / "report" / "runs.jsonl"

    results = await run_suite(
        agent,
        [_case("retry_case")],
        model="fake:model",
        store=store,
        operational_attempts=3,
        checkpoint_path=checkpoint,
    )

    assert agent.calls == 2
    assert len(results) == 1
    run = results[0][1]
    assert run.attempt == 2
    assert len(run.attempt_history) == 2
    assert run.attempt_history[0].retryable_error is True
    assert run.attempt_history[0].error_type == "TimeoutError"
    assert run.attempt_history[1].error is None

    records = [json.loads(line) for line in checkpoint.read_text().splitlines()]
    assert len(records) == 1
    assert [attempt["attempt"] for attempt in records[0]["attempts"]] == [1, 2]
    assert records[0]["attempts"][0]["error"].startswith("TimeoutError:")

    summary = write_report(
        results,
        checkpoint.parent,
        model="fake:model",
        runs_already_written=True,
        expected_cases=1,
    )
    assert summary["attempts"]["total"] == 2
    assert summary["attempts"]["retried_cases"] == 1
    assert summary["attempts"]["recovered_after_retry"] == 1
    assert summary["operational_errors"] == 1


@pytest.mark.asyncio
async def test_authentication_error_stops_new_cases_without_retry():
    class AuthenticationError(Exception):
        status_code = 401

    agent = _SequencedAgent([AuthenticationError("bad key")] * 3)
    store = SimpleNamespace(corpus_version="test-corpus")
    results = await run_suite(
        agent,
        [_case("fatal_1"), _case("fatal_2"), _case("fatal_3")],
        model="fake:model",
        store=store,
        concurrency=1,
        operational_attempts=3,
    )

    assert agent.calls == 1
    assert len(results) == 1
    run = results[0][1]
    assert run.fatal_error is True
    assert run.retryable_error is False
    assert run.error_status_code == 401
    assert len(run.attempt_history) == 1


@pytest.mark.asyncio
async def test_unknown_error_is_not_retried():
    agent = _SequencedAgent([ValueError("program defect")])
    results = await run_suite(
        agent,
        [_case("unknown")],
        model="fake:model",
        store=SimpleNamespace(corpus_version="test-corpus"),
        operational_attempts=3,
    )
    assert agent.calls == 1
    assert len(results[0][1].attempt_history) == 1
    assert results[0][1].retryable_error is False
    assert results[0][1].fatal_error is False


@pytest.mark.asyncio
async def test_grader_exception_is_checkpointed_and_stops_new_cases(tmp_path, monkeypatch):
    def broken_grader(*_args, **_kwargs):
        raise RuntimeError("grader defect")

    monkeypatch.setattr("evals.agentic.runner.score_run", broken_grader)
    checkpoint = tmp_path / "report" / "runs.jsonl"
    agent = _SequencedAgent(["ok", "ok"])
    results = await run_suite(
        agent,
        [_case("grader_1"), _case("grader_2")],
        model="fake:model",
        store=SimpleNamespace(corpus_version="test-corpus"),
        concurrency=1,
        checkpoint_path=checkpoint,
    )

    assert agent.calls == 1
    assert len(results) == 1
    assert results[0][1].error_type == "ScoringError"
    assert results[0][2].failure_reasons[0].startswith("grader:error:")
    record = json.loads(checkpoint.read_text().strip())
    assert record["error_type"] == "ScoringError"


def test_trace_marks_structured_error_and_turn_index():
    trace = EvalTraceHandler()
    trace.on_tool_start(
        {"name": "read_passages"},
        '{"locator":"t:bad"}',
        run_id="tool-1",
        metadata={"turn_index": 2},
    )
    trace.on_tool_end('{"error":"invalid locator"}', run_id="tool-1")

    assert len(trace.events) == 1
    event = trace.events[0]
    assert event.turn_index == 2
    assert event.error == "StructuredToolError: invalid locator"
    assert event.output == {"error": "invalid locator"}


def test_limit_parser_rejects_zero_and_negative():
    assert _positive_int("3") == 3
    with pytest.raises(argparse.ArgumentTypeError):
        _positive_int("0")
    with pytest.raises(argparse.ArgumentTypeError):
        _positive_int("-1")


def test_summary_aggregates_all_attempt_usage_and_quality_metrics():
    first = EvalAttempt(
        1,
        [],
        "",
        [],
        latency_ms=10,
        usage_by_model={
            "fake-v1": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
        },
        error="TimeoutError: temporary",
        error_type="TimeoutError",
        retryable_error=True,
    )
    second = EvalAttempt(
        2,
        ["ok"],
        "ok",
        [],
        latency_ms=20,
        usage_by_model={
            "fake-v1": {"input_tokens": 50, "output_tokens": 30, "total_tokens": 80}
        },
    )
    run = EvalRun(
        "metrics",
        "fake:model",
        "test-corpus",
        ["ok"],
        "ok",
        [],
        latency_ms=20,
        usage_by_model=second.usage_by_model,
        attempt=2,
        attempt_history=[first, second],
    )
    checks = [
        CheckResult("citation:0:valid", "grounding", True, True, 1, ""),
        CheckResult("citation:0:lineage", "grounding", False, True, 1, ""),
        CheckResult("source:DOC@A:s:x", "grounding", True, True, 1, ""),
        CheckResult("tool:forbidden", "trajectory", True, True, 1, ""),
        CheckResult("tool:no_errors", "trajectory", True, True, 1, ""),
    ]
    score = EvalScore(
        "metrics",
        False,
        0.8,
        {"factual": 1, "grounding": 0.5, "trajectory": 1},
        checks,
        ["citation:0:lineage: missing"],
    )
    summary = build_summary(
        [(_case("metrics"), run, score)],
        model="fake:model",
        input_cost_per_million=1.0,
        output_cost_per_million=2.0,
    )

    assert summary["tokens"] == {
        "input_tokens": 150,
        "output_tokens": 50,
        "total_tokens": 200,
    }
    assert summary["citation_validity"]["rate"] == 1.0
    assert summary["citation_lineage"]["rate"] == 0.0
    assert summary["gold_source_coverage"]["rate"] == 1.0
    assert summary["tool_policy"]["rate"] == 1.0
    assert summary["cost"]["estimated_usd"] == pytest.approx(0.00025)
    assert summary["top_failure_checks"] == [("citation:0:lineage", 1)]
