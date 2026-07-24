from __future__ import annotations

import json

import pytest

from evals.agentic.schema import AgenticCase, AnswerCheck
from evals.merge_agentic_runs import MergeValidationError, merge_run_reports


def _case(case_id):
    return AgenticCase(case_id, "test", (f"q-{case_id}",), "fixture",
                       (AnswerCheck("a", "all_patterns", "a", patterns=("ok",)),), ())


CASES = [_case("a"), _case("b")]


def _record(case_id, answer, *, corpus="v1", model="m"):
    return {
        "case_id": case_id, "category": "test", "model": model,
        "corpus_version": corpus, "user_turns": [f"q-{case_id}"],
        "assistant_answers": [answer], "final_answer": answer, "attempt": 1,
        "attempts": [{"attempt": 1, "assistant_answers": [answer],
                      "final_answer": answer, "tool_trace": []}],
        "tool_trace": [], "score": {"case_id": case_id, "passed": answer == "ok",
            "total": 1 if answer == "ok" else 0,
            "dimensions": {"factual": 1 if answer == "ok" else 0},
            "checks": [], "failure_reasons": []},
    }


def _write(path, records):
    path.write_text("".join(json.dumps(x) + "\n" for x in records), encoding="utf-8")


def test_merge_replaces_case_and_appends_attempt_history(tmp_path):
    base, retry, out = tmp_path / "base.jsonl", tmp_path / "retry.jsonl", tmp_path / "out"
    _write(base, [_record("a", "ok"), _record("b", "bad")])
    _write(retry, [_record("b", "ok")])
    summary = merge_run_reports(base, retry, out, cases=CASES)
    records = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    assert summary["passed"] == 2
    assert records[1]["final_answer"] == "ok"
    assert [x["attempt"] for x in records[1]["attempts"]] == [1, 2]
    assert json.loads((out / "merge-manifest.json").read_text())["replaced_case_ids"] == ["b"]
    with pytest.raises(FileExistsError):
        merge_run_reports(base, retry, out, cases=CASES)


def test_merge_fails_before_output_on_mismatch(tmp_path):
    base, retry, out = tmp_path / "base.jsonl", tmp_path / "retry.jsonl", tmp_path / "out"
    _write(base, [_record("a", "ok"), _record("b", "bad")])
    _write(retry, [_record("b", "ok", corpus="other")])
    with pytest.raises(MergeValidationError, match="corpus mismatch"):
        merge_run_reports(base, retry, out, cases=CASES)
    assert not out.exists()
