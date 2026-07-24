#!/usr/bin/env python3
"""Run the frozen retrieval-only benchmark and persist JSON/Markdown reports."""

from __future__ import annotations

import argparse
from pathlib import Path

from agent.corpus import CorpusStore
from evals.retrieval_benchmark import load_dataset, run_benchmark


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus-dir", type=Path)
    parser.add_argument("--gold", type=Path)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args()
    store = CorpusStore(args.corpus_dir) if args.corpus_dir else CorpusStore()
    meta, cases = load_dataset(args.gold) if args.gold else load_dataset()
    summary = run_benchmark(store, meta, cases, args.report_dir)
    print(f"queries={summary['query_count']} corpus={summary['corpus_version']}")
    print(" ".join(f"{key}={value:.3f}" for key, value in summary["overall"].items()))
    print(args.report_dir / "summary.md")


if __name__ == "__main__":
    main()
