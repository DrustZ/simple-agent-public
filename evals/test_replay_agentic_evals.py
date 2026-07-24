"""Regression tests for no-provider deterministic replay/rescore."""

from __future__ import annotations

import json

import pytest

from evals.agentic.schema import AgenticCase, AnswerCheck, ObservationRequirement
from evals.replay_agentic_evals import ReplayValidationError, replay_and_rescore


class _Store:
    corpus_version = "corpus-v1"
    _by_id = {}

    def __init__(self):
        self.calls = []

    def read(self, **args):
        self.calls.append(args)
        return {
            "doc_id": "DOC-1", "rev": "A", "corpus_version": self.corpus_version,
            "value": 42,
            "items": [{"citation": {
                "doc_id": "DOC-1", "rev": "A", "locator": "t:0:r:1"
            }}],
        }


CASE = AgenticCase(
    id="saved_1", category="test", user_turns=("What is it?",),
    description="fixture",
    answer_checks=(AnswerCheck("ok", "all_patterns", "ok", patterns=(r"42",)),),
    observations=(ObservationRequirement(
        "read_passages",
        (("doc_id", "DOC-1"), ("rev", "A"), ("locator", "t:0:r:1")),
        ("value",), "eq", 42, "value",
    ),),
    required_tools=("read_passages",),
)


def _write_source(path, version="corpus-v1"):
    path.write_text(json.dumps({
        "case_id": "saved_1", "model": "saved:model", "corpus_version": version,
        "user_turns": ["What is it?"], "assistant_answers": ["It is 42."],
        "final_answer": "It is 42.", "attempt": 1,
        "tool_trace": [{"name": "read_passages", "args": {
            "doc_id": "DOC-1", "rev": "A", "locator": "t:0:r:1"
        }, "error": None, "run_id": "r1", "turn_index": 0}],
        "score": {"passed": False, "total": 0.2}, "verifier": "old",
    }) + "\n", encoding="utf-8")


def test_replays_current_output_and_writes_labeled_non_overwriting_report(tmp_path):
    source = tmp_path / "runs.jsonl"
    _write_source(source)
    original = source.read_bytes()
    store = _Store()
    summary = replay_and_rescore(source, tmp_path / "out", store, cases=[CASE])

    assert source.read_bytes() == original
    # One replay call plus the scorer's independent gold-oracle call.
    assert store.calls == [
        {"doc_id": "DOC-1", "rev": "A", "locator": "t:0:r:1"},
        {"doc_id": "DOC-1", "rev": "A", "locator": "t:0:r:1"},
    ]
    assert summary["provider_calls"] == 0
    record = json.loads((tmp_path / "out" / "rescored-runs.jsonl").read_text())
    assert record["artifact_kind"] == "deterministic_replay_rescore"
    assert record["observed_citation_keys"] == [
        {"doc_id": "DOC-1", "rev": "A", "locator": "t:0:r:1"}
    ]
    assert record["rescored_score"]["passed"] is True


def test_refuses_corpus_mismatch_before_any_tool_call(tmp_path):
    source = tmp_path / "runs.jsonl"
    _write_source(source, version="other")
    store = _Store()
    with pytest.raises(ReplayValidationError, match="corpus_version mismatch"):
        replay_and_rescore(source, tmp_path / "out", store, cases=[CASE])
    assert store.calls == []
    assert not (tmp_path / "out").exists()
