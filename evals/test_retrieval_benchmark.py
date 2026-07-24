"""Contracts for the versioned retrieval-only holdout."""

from __future__ import annotations

from evals.retrieval_benchmark import load_dataset, run_benchmark, validate_dataset
from evals.retrieval_benchmark.benchmark import locator_covers


def test_retrieval_gold_is_live_and_balanced(store):
    meta, cases = load_dataset()
    validate_dataset(store, meta, cases)
    assert len(cases) == 30
    assert {case.slice for case in cases} == set(meta["slices"])
    assert all(sum(c.slice == name for c in cases) == 6 for name in meta["slices"])
    assert all(case.gold for case in cases)


def test_retrieval_benchmark_is_agent_independent():
    import evals.retrieval_benchmark.benchmark as module

    source = module.Path(module.__file__).read_text(encoding="utf-8")
    assert "agentic.cases" not in source
    assert "create_agent" not in source


def test_table_locator_coverage_is_range_aware():
    assert locator_covers("t:3:r:60-69", "t:3:r:67")
    assert not locator_covers("t:3:r:60-66", "t:3:r:67")
    assert not locator_covers("t:2:r:60-69", "t:3:r:67")


def test_full_retrieval_benchmark_runs_without_model(store, tmp_path):
    meta, cases = load_dataset()
    summary = run_benchmark(store, meta, cases, tmp_path)
    assert summary["query_count"] == 30
    assert set(summary["overall"]) == {
        "Recall@1", "Recall@3", "Recall@5", "Recall@10", "MRR@10", "nDCG@10"
    }
    assert (tmp_path / "results.json").exists()
    assert (tmp_path / "summary.md").exists()
