#!/usr/bin/env python3
"""Build all corpus artifacts: DOCX -> converted_md/ -> corpus.db (FTS5).

Usage:
    uv run python scripts/build_corpus.py [--force-convert] [--force-index]
        [--source-dir medAIdata] [--output-dir medAIdata/converted_md]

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

from agent.corpus.ingest import convert_all_atomic
from agent.corpus.store import CorpusStore

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "medAIdata"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force-convert", action="store_true")
    ap.add_argument("--force-index", action="store_true")
    ap.add_argument(
        "--source-dir",
        type=Path,
        default=SRC,
        help="directory containing source DOCX files (default: medAIdata)",
    )
    ap.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="converted corpus directory (default: SOURCE_DIR/converted_md)",
    )
    args = ap.parse_args()
    source = args.source_dir.resolve()
    destination = (
        args.output_dir.resolve()
        if args.output_dir is not None
        else source / "converted_md"
    )

    def _source_fp() -> str:
        import hashlib
        return hashlib.sha256("".join(
            f"{p.name}:{p.stat().st_size};" for p in sorted(source.glob("*.docx"))
            if not p.name.startswith("~$")).encode()).hexdigest()[:16]

    stale = True
    if (destination / "manifest.json").exists() and not args.force_convert:
        stats = json.loads((destination / "stats.json").read_text(encoding="utf-8"))
        stale = stats.get("source_fingerprint") != _source_fp()
        if stale:
            print("source DOCX files changed since last conversion — reconverting")
    if args.force_convert or stale:
        print(f"converting {source} -> {destination}")
        stats = convert_all_atomic(source, destination)
        print(f"converted {stats['total_files']} files, "
              f"corpus_version={stats['corpus_version']}, "
              f"unparsed={stats['unparsed']}")
    else:
        print(f"conversion up to date ({stats['total_files']} files, "
              f"{stats['corpus_version']})")

    store = CorpusStore(destination)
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
