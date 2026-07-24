#!/usr/bin/env python3
"""Build all corpus artifacts: DOCX -> converted_md/ -> corpus.db (FTS5).

Usage:
    uv run python scripts/build_corpus.py [--force-convert] [--force-index]

Idempotent: conversion is skipped when converted_md/ exists (use --force-convert
after changing ingestion code); the SQLite index rebuilds automatically whenever
its stored corpus_version differs from the manifest.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from agent.corpus.ingest import convert_all
from agent.corpus.store import CorpusStore

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "medAIdata"
DST = SRC / "converted_md"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force-convert", action="store_true")
    ap.add_argument("--force-index", action="store_true")
    args = ap.parse_args()

    if args.force_convert or not (DST / "manifest.json").exists():
        print(f"converting {SRC} -> {DST}")
        stats = convert_all(SRC, DST)
        print(f"converted {stats['total_files']} files, "
              f"corpus_version={stats['corpus_version']}, "
              f"unparsed={stats['unparsed']}")
    else:
        stats = json.loads((DST / "stats.json").read_text())
        print(f"conversion up to date ({stats['total_files']} files, "
              f"{stats['corpus_version']})")

    store = CorpusStore(DST)
    store.build(force=args.force_index)
    con = store.db
    n_chunks = con.execute("SELECT count(*) FROM chunk_store").fetchone()[0]
    n_rows = con.execute("SELECT count(*) FROM rows").fetchone()[0]
    n_refs = con.execute("SELECT count(*) FROM refs").fetchone()[0]
    print(f"index ready: {n_chunks} chunks, {n_rows} rows, {n_refs} ref edges "
          f"-> {store.db_path}")
    return 1 if stats["unparsed"] else 0


if __name__ == "__main__":
    sys.exit(main())
