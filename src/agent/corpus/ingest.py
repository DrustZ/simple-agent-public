"""DOCX -> three-layer corpus artifacts (converted_md/).

Per document dir (DOCID@REV/):
  document.md           lossy markdown projection (frontmatter, padding stripped)
  manifest.json         per-file record
  tables/table-NNN.jsonl canonical rows: (table,row,col) coords + gridSpan/vMerge

Global: manifest.json (catalog + 4-state lifecycle resolution), refs.jsonl
(reference edges), stats.json (ALL forensic numbers -- generated, never
hand-maintained). Deterministic and idempotent; raw DOCX never modified.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from agent.corpus.naming import normalize_ref, parse_filename, sw_key
from agent.corpus.refs import extract_ids, is_requirement_id

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
LOG_LINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+(INFO|DEBUG|WARN|WARNING|ERROR)\b")


# ---------------------------------------------------------------- extraction

def _cell_text(tc) -> str:
    return " ".join(t.text for t in tc.iter(W + "t") if t.text).strip()


def _cell_meta(tc) -> tuple[int, str | None]:
    """(gridSpan, vMerge) from tcPr. vMerge: 'restart' | 'continue' | None."""
    tcpr = tc.find(W + "tcPr")
    span, vmerge = 1, None
    if tcpr is not None:
        gs = tcpr.find(W + "gridSpan")
        if gs is not None:
            span = int(gs.get(W + "val", "1"))
        vm = tcpr.find(W + "vMerge")
        if vm is not None:
            vmerge = vm.get(W + "val", "continue")
    return span, vmerge


def _extract_table(tbl: Table) -> tuple[list[dict], int]:
    """Canonical rows with coordinates + merge context. Fully-empty rows dropped
    (Excel flattening pads sheets to exactly 1000 rows) but counted.

    vMerge continuation cells inherit the restart cell's text as 'eff'
    (effective text): a result row like '... | PASS' keeps its link to the
    Requirement-ID that lives in the merged cell above it. Raw text and merge
    metadata are preserved unchanged."""
    rows, total = [], 0
    carry: dict[int, str] = {}  # grid column -> text of the vMerge restart cell
    # oxml iteration: python-docx has no public per-cell merge API
    for ri, tr in enumerate(tbl._tbl.iterchildren(W + "tr")):
        total += 1
        cells = []
        grid = 0
        for ci, tc in enumerate(tr.iterchildren(W + "tc")):
            text = _cell_text(tc)
            span, vmerge = _cell_meta(tc)
            cell = {"c": ci, "text": text}
            if span > 1:
                cell["gridSpan"] = span
            if vmerge:
                cell["vMerge"] = vmerge
            if vmerge == "restart":
                carry[grid] = text
            elif vmerge == "continue":
                inh = carry.get(grid)
                if inh and not text:
                    cell["eff"] = inh
            else:
                carry.pop(grid, None)
            grid += span
            cells.append(cell)
        if any(c["text"] for c in cells):
            rows.append({"r": ri, "cells": cells})
    return rows, total


def _md_table(rows: list[dict]) -> list[str]:
    """GFM table sized by the WIDEST row, not the first one.

    Flattened workbooks routinely open with a merged banner row (one cell with
    gridSpan=7). Sizing the separator from that row yields a 1-column GFM table
    and every data column is silently dropped by the markdown parser — the
    cited evidence row would render as a single cell in the viewer.
    """
    if not rows:
        return [""]
    width = max(len(row["cells"]) for row in rows)
    out = []
    for i, row in enumerate(rows):
        cells = [c["text"].replace("|", "\\|").replace("\n", " ")
                 for c in row["cells"]]
        cells += [""] * (width - len(cells))
        out.append("| " + " | ".join(cells) + " |")
        if i == 0:
            out.append("|" + "---|" * width)
    out.append("")
    return out


def _heading_level(p: Paragraph) -> int:
    try:
        name = p.style.name or ""
    except Exception:
        return 0
    m = re.match(r"Heading (\d)", name)
    return int(m.group(1)) if m else 0


_HDR_DATE_RE = re.compile(r"\b(\d{1,2}\s+[A-Z][a-z]{2,8}\s+\d{4}|\d{4}-\d{2}-\d{2})\b")
_HDR_REV_RE = re.compile(r"\bRev(?:ision)?\.?\s*:?\s*([A-Z])\b")


def _header_metadata(doc: Document, filename_rev: str) -> tuple[dict, list[str]]:
    """Page headers carry effective dates and revision letters the body lacks.
    Returns (fields, warnings) — warnings flag header/filename rev conflicts."""
    texts: list[str] = []
    for sec in doc.sections:
        hdr = sec.header
        if hdr is None:
            continue
        texts += [p.text.strip() for p in hdr.paragraphs if p.text.strip()]
        for tbl in hdr.tables:
            for tr in tbl._tbl.iterchildren(W + "tr"):
                texts += [t for t in (_cell_text(tc) for tc in
                                      tr.iterchildren(W + "tc")) if t]
    blob = " | ".join(texts)
    fields = {"header_text": blob[:300] or None,
              "header_effective_date": None, "header_rev": None}
    warnings = []
    m = _HDR_DATE_RE.search(blob)
    if m:
        fields["header_effective_date"] = m.group(1)
    m = _HDR_REV_RE.search(blob)
    if m:
        fields["header_rev"] = m.group(1)
        if m.group(1) != filename_rev:
            warnings.append(f"header revision '{m.group(1)}' conflicts with "
                            f"filename revision '{filename_rev}'")
    return fields, warnings


def convert_file(path: Path, meta: dict, dst: Path) -> dict:
    """Convert one DOCX; returns its manifest record (with '_refs' side channel)."""
    doc = Document(str(path))
    dirname = f"{meta['doc_id']}@{meta['revision']}" + (".1" if meta["duplicate"] else "")
    outdir = dst / dirname
    (outdir / "tables").mkdir(parents=True, exist_ok=True)

    md: list[str] = []
    section = ""
    tables_meta = []
    ti = 0
    word_count = 0
    log_buf: list[str] = []
    texts: list[tuple[str, str]] = []  # (locator, text) — edge provenance

    def flush_logs():
        nonlocal log_buf
        if log_buf:
            md.extend(["```text  <!-- device-log noise: excluded from search index -->"]
                      + log_buf + ["```", ""])
            log_buf = []

    for item in doc.iter_inner_content():  # public API (python-docx>=1.2)
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            if LOG_LINE_RE.match(text):
                log_buf.append(text)
                continue
            flush_logs()
            lvl = _heading_level(item)
            if lvl:
                section = text
                md.append("#" * min(lvl + 1, 6) + " " + text)
            else:
                md.append(text)
            md.append("")
            word_count += len(text.split())
            texts.append((f"s:{section}", text))
        elif isinstance(item, Table):
            flush_logs()
            ti += 1
            rows, total = _extract_table(item)
            tpath = outdir / "tables" / f"table-{ti:03d}.jsonl"
            with tpath.open("w", encoding="utf-8") as f:
                for row in rows:
                    rec = {"t": ti, "section": section, **row}
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            tables_meta.append({"t": ti, "section": section,
                                "rows_total": total, "rows_kept": len(rows)})
            md.extend(_md_table(rows))
            for row in rows:
                for c in row["cells"]:
                    if c["text"]:
                        word_count += len(c["text"].split())
                        texts.append((f"t:{ti}:r:{row['r']}", c["text"]))
    flush_logs()

    links = []
    for rel in doc.part.rels.values():
        if rel.reltype.endswith("/hyperlink") and rel.is_external:
            links.append(rel.target_ref)

    header_fields, header_warnings = _header_metadata(doc, meta["revision"])

    empty = word_count == 0
    manifest = {
        **{k: meta[k] for k in ("doc_id", "doc_type", "proj", "revision", "title",
                                 "file_status", "signed", "sw_version")},
        **header_fields,
        "duplicate_of": f"{meta['doc_id']}@{meta['revision']}" if meta["duplicate"] else None,
        "empty": empty,
        "searchable": not empty,
        "flattened_workbook": any(t["section"].startswith("Sheet:") for t in tables_meta),
        "word_count": word_count,
        "tables": tables_meta,
        "rows_total": sum(t["rows_total"] for t in tables_meta),
        "rows_kept": sum(t["rows_kept"] for t in tables_meta),
        "links": sorted(set(links)),
        "link_count": len(links),
        "source_path": f"../{path.name}",
        "source_hash": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        "dir": dirname,
        "conversion_warnings": header_warnings + (
            ["empty document body"] if empty else []),
    }

    fm = "\n".join(
        f"{k}: {json.dumps(manifest[k], ensure_ascii=False)}"
        for k in ("doc_id", "doc_type", "revision", "title", "file_status", "signed",
                  "sw_version", "empty", "searchable", "source_path")
    )
    body = "\n".join(md) if md else "*(empty document body — searchable: false)*"
    (outdir / "document.md").write_text(f"---\n{fm}\n---\n\n{body}\n", encoding="utf-8")
    (outdir / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    if not any((outdir / "tables").glob("*.jsonl")):
        shutil.rmtree(outdir / "tables", ignore_errors=True)

    # reference edges (overlapping-safe, TYPO_MAP-normalized) with PROVENANCE —
    # each edge keeps up to 3 (locator, span, raw) samples so trace_references
    # can answer "which row established this edge". Normalization happens before
    # the self-check so a typo'd self-reference (DHF-008 citing 'DHF-P01-008')
    # is dropped as a self-edge.
    refs: dict[str, dict] = {}
    for loc, text in texts:
        for rid, raw in extract_ids(text):
            if not is_requirement_id(rid):
                rid = normalize_ref(rid)
            if rid == meta["doc_id"]:
                continue
            e = refs.setdefault(rid, {"n": 0, "raw_ids": set(), "samples": []})
            e["n"] += 1
            e["raw_ids"].add(raw)
            if len(e["samples"]) < 3:
                e["samples"].append({"loc": loc, "span": text[:160]})
    manifest["_refs"] = {rid: {"n": e["n"], "raw_ids": sorted(e["raw_ids"])[:3],
                               "samples": e["samples"]}
                         for rid, e in refs.items()}
    return manifest


# ---------------------------------------------------------------- lifecycle

def resolve_lifecycle(files: list[dict]) -> dict:
    """4-state revision resolution -- never silently manufactures a 'latest'.

    States: all_obsolete | preferred_with_evidence | ambiguous.
    (File-level 'obsolete'/'not_marked_obsolete' lives on each file record.)
    """
    active = [f for f in files
              if f["file_status"] == "not_marked_obsolete" and not f["duplicate_of"]]
    all_revs = sorted({f["revision"] for f in files})
    if not active:
        return {"state": "all_obsolete", "preferred_rev": None,
                "basis": "every revision on file is marked Obsolete",
                "candidates": all_revs}
    if len(active) == 1:
        f = active[0]
        return {"state": "preferred_with_evidence", "preferred_rev": f["revision"],
                "basis": "single non-obsolete revision", "candidates": [f["revision"]]}
    if all(f["sw_version"] for f in active):
        best = max(active, key=lambda f: sw_key(f["sw_version"]))
        order = ", ".join(f"{f['revision']}={f['sw_version']}" for f in active)
        return {"state": "preferred_with_evidence", "preferred_rev": best["revision"],
                "basis": f"sw_version ordering ({order}); rev-letter order not trusted",
                "candidates": sorted(f["revision"] for f in active)}
    cands = sorted((f["revision"] for f in active), reverse=True)
    return {"state": "ambiguous", "preferred_rev": None,
            "basis": "multiple non-obsolete revisions; rev-letter ordering is an UNVERIFIED "
                     "candidate ranking (corroborate via revision-history dates / ECRs)",
            "candidates": cands}


# ---------------------------------------------------------------- pipeline

def convert_all(src: Path, dst: Path, verbose: bool = True) -> dict:
    """Full conversion pipeline. Returns stats dict (also written to stats.json)."""
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)

    unparsed, manifests = [], []
    for path in sorted(src.glob("*.docx")):
        if path.name.startswith("~$"):
            continue
        meta = parse_filename(path.name)
        if meta is None:
            unparsed.append(path.name)
            continue
        manifests.append(convert_file(path, meta, dst))
        if verbose:
            sys.stdout.write(".")
            sys.stdout.flush()
    if verbose:
        print()

    by_id: dict[str, list[dict]] = defaultdict(list)
    for m in manifests:
        by_id[m["doc_id"]].append(m)
    rollups = {did: {"files": sorted({f["revision"] for f in fs}),
                     "resolution": resolve_lifecycle(fs)}
               for did, fs in sorted(by_id.items())}

    known_ids = set(by_id)
    edges, dangling_ids, cited_ids = [], set(), set()
    for m in manifests:
        for rid, info in m.pop("_refs").items():
            resolved = rid in known_ids
            cited_ids.add(rid)
            if not resolved and not is_requirement_id(rid):
                dangling_ids.add(rid)
            edges.append({"from": m["dir"], "from_doc": m["doc_id"],
                          "from_rev": m["revision"], "to_id": rid,
                          "n": info["n"], "resolved": resolved,
                          "raw_ids": info["raw_ids"],
                          "samples": info["samples"]})
    with (dst / "refs.jsonl").open("w", encoding="utf-8") as f:
        for e in edges:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    docs_json = json.dumps(manifests, sort_keys=True)
    corpus_version = "mfst-" + hashlib.sha256(docs_json.encode()).hexdigest()[:10]
    (dst / "manifest.json").write_text(json.dumps(
        {"corpus_version": corpus_version, "total_files": len(manifests),
         "documents": manifests, "doc_ids": rollups}, indent=1, ensure_ascii=False), encoding="utf-8")

    per_type: dict[str, dict] = {}
    for t in sorted({m["doc_type"] for m in manifests}):
        fs = [m for m in manifests if m["doc_type"] == t]
        ids = {m["doc_id"] for m in fs}
        ne_ids = {m["doc_id"] for m in fs if not m["empty"]}
        pref = {d for d in ids if rollups[d]["resolution"]["state"] != "all_obsolete"} & ne_ids
        per_type[t] = {"physical_files": len(fs),
                       "non_empty_revisions": len([m for m in fs if not m["empty"]]),
                       "logical_ids": len(ids),
                       "non_empty_logical_ids": len(ne_ids),
                       "preferred_ids": len(pref)}
    doc_id_like = {i for i in cited_ids if not is_requirement_id(i)}
    source_fp = hashlib.sha256("".join(
        f"{p.name}:{p.stat().st_size};" for p in sorted(src.glob("*.docx"))
        if not p.name.startswith("~$")).encode()).hexdigest()[:16]
    stats = {
        "corpus_version": corpus_version,
        "source_fingerprint": source_fp,
        "header_rev_conflicts": sorted(
            m["dir"] for m in manifests
            if any("header revision" in w for w in m["conversion_warnings"])),
        "header_effective_dates": len(
            [m for m in manifests if m["header_effective_date"]]),
        "total_files": len(manifests),
        "unparsed": unparsed,
        "per_type": per_type,
        "empty_files": sorted(m["dir"] for m in manifests if m["empty"]),
        "obsolete_files": len([m for m in manifests if m["file_status"] == "obsolete"]),
        "all_obsolete_ids": sorted(d for d, r in rollups.items()
                                   if r["resolution"]["state"] == "all_obsolete"),
        "ambiguous_ids": sorted(d for d, r in rollups.items()
                                if r["resolution"]["state"] == "ambiguous"),
        "duplicates": sorted(m["dir"] for m in manifests if m["duplicate_of"]),
        "cited_doc_ids": len(doc_id_like),
        "dangling_doc_ids": len(dangling_ids),
        "files_with_links": len([m for m in manifests if m["link_count"]]),
        "external_links_total": sum(m["link_count"] for m in manifests),
        "rows_total": sum(m["rows_total"] for m in manifests),
        "rows_kept": sum(m["rows_kept"] for m in manifests),
    }
    (dst / "stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    return stats


def convert_all_atomic(src: Path, dst: Path, verbose: bool = True) -> dict:
    """Build a complete sibling snapshot before replacing a live corpus.

    ``convert_all`` intentionally owns and clears its destination, which is
    useful for temporary/test directories but unsafe when ``dst`` is serving
    searches. This wrapper confines partial output to a staging directory and
    keeps the prior snapshot available for rollback if conversion or publish
    fails. The two directory renames leave only a tiny commit window instead
    of exposing minutes of alphabetically partial documents.
    """
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(
        prefix=f".{dst.name}.staging-", dir=dst.parent,
    ))
    backup = dst.parent / f".{dst.name}.previous-{os.getpid()}"
    try:
        stats = convert_all(src, staging, verbose=verbose)
        # Publish a self-contained, query-ready snapshot. A conversion without
        # its FTS/reference index would still expose a post-swap partial state.
        from agent.corpus.store import CorpusStore

        CorpusStore(staging).build()
        if backup.exists():
            shutil.rmtree(backup)
        had_previous = dst.exists()
        if had_previous:
            os.replace(dst, backup)
        try:
            os.replace(staging, dst)
        except Exception:
            if had_previous and backup.exists() and not dst.exists():
                os.replace(backup, dst)
            raise
        if backup.exists():
            shutil.rmtree(backup)
        return stats
    finally:
        if staging.exists():
            shutil.rmtree(staging)
