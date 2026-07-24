"""SQLite catalog + FTS5/BM25 index over converted_md/ artifacts.

Layered retrieval stack (docs/design/02-architecture.md ADR-3):
  exact ID/title -> catalog tables
  topical        -> FTS5 BM25 over structure-aware chunks
  traceability   -> refs edge table

FTS5 tokenizer keeps IDs atomic ('VVPR-P01-081', '820.30') via tokenchars.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE documents(
    doc_id TEXT, rev TEXT, dir TEXT PRIMARY KEY, doc_type TEXT, proj TEXT,
    title TEXT, file_status TEXT, signed INT, empty INT, searchable INT,
    duplicate_of TEXT, sw_version TEXT, flattened INT, word_count INT,
    source_path TEXT
);
CREATE TABLE resolution(
    doc_id TEXT PRIMARY KEY, state TEXT, preferred_rev TEXT, basis TEXT,
    candidates TEXT, files TEXT
);
CREATE TABLE rows(
    dir TEXT, doc_id TEXT, rev TEXT, t INT, r INT, section TEXT, cells TEXT
);
CREATE INDEX rows_doc ON rows(dir, t, r);
CREATE TABLE refs(
    from_dir TEXT, from_doc TEXT, from_rev TEXT, to_id TEXT, n INT, resolved INT,
    raw_ids TEXT, samples TEXT
);
CREATE INDEX refs_from ON refs(from_doc);
CREATE INDEX refs_to ON refs(to_id);
CREATE TABLE chunk_store(
    id INTEGER PRIMARY KEY, doc_id TEXT, rev TEXT, dir TEXT, doc_type TEXT,
    file_status TEXT, kind TEXT, section TEXT, locator TEXT, text TEXT
);
CREATE VIRTUAL TABLE chunks USING fts5(
    doc_id, section, text,
    content='chunk_store', content_rowid='id',
    tokenize="unicode61 tokenchars '-_.'"
);
-- term vocabulary of the index: the only trustworthy source for typo
-- correction, since a suggestion must be a term that actually occurs
CREATE VIRTUAL TABLE chunks_vocab USING fts5vocab(chunks, 'row');
"""

# Bump when SCHEMA changes so existing corpus.db files rebuild even though the
# corpus itself (and therefore corpus_version) is unchanged.
SCHEMA_VERSION = "2"

NOISE_FENCE = "```text  <!-- device-log noise"
SECTION_CHUNK_CHARS = 1800
ROW_GROUP_SIZE = 10


# ------------------------------------------------------------- index build

def _iter_md_sections(md_body: str):
    """Yield (section_heading, paragraph_text) skipping tables & noise fences."""
    section, in_noise, in_table = "", False, False
    for line in md_body.splitlines():
        if line.startswith(NOISE_FENCE):
            in_noise = True
            continue
        if in_noise:
            if line.startswith("```"):
                in_noise = False
            continue
        if line.startswith("|"):
            in_table = True
            continue
        if in_table and not line.strip():
            in_table = False
            continue
        if line.startswith("#"):
            section = line.lstrip("# ").strip()
            continue
        if line.strip():
            yield section, line.strip()


def _section_chunks(md_body: str):
    """Heading-bounded chunks of ~SECTION_CHUNK_CHARS from narrative prose."""
    buf: list[str] = []
    cur_section, start_offset, size = "", 0, 0
    for section, para in _iter_md_sections(md_body):
        if (section != cur_section and buf) or size > SECTION_CHUNK_CHARS:
            yield cur_section, start_offset, "\n".join(buf)
            buf, size, start_offset = [], 0, start_offset + 1
        if section != cur_section:
            cur_section, start_offset = section, 0
        buf.append(para)
        size += len(para)
    if buf:
        yield cur_section, start_offset, "\n".join(buf)


def build_index(db_path: Path, converted: Path, manifest: dict) -> None:
    db_path.unlink(missing_ok=True)
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    con.execute("INSERT INTO meta VALUES('corpus_version', ?)",
                (manifest["corpus_version"],))
    con.execute("INSERT INTO meta VALUES('schema_version', ?)", (SCHEMA_VERSION,))

    docs = manifest["documents"]
    con.executemany(
        "INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(d["doc_id"], d["revision"], d["dir"], d["doc_type"], d["proj"], d["title"],
          d["file_status"], int(d["signed"]), int(d["empty"]), int(d["searchable"]),
          d["duplicate_of"], d["sw_version"], int(d["flattened_workbook"]),
          d["word_count"], d["source_path"]) for d in docs])
    con.executemany(
        "INSERT INTO resolution VALUES(?,?,?,?,?,?)",
        [(did, r["resolution"]["state"], r["resolution"]["preferred_rev"],
          r["resolution"]["basis"], json.dumps(r["resolution"]["candidates"]),
          json.dumps(r["files"])) for did, r in manifest["doc_ids"].items()])

    def _edge_row(e: dict) -> tuple:
        from_dir = e["from"]
        doc, _, rev = from_dir.partition("@")
        return (from_dir, e.get("from_doc", doc),
                e.get("from_rev", rev.split(".")[0]), e["to_id"], e["n"],
                int(e["resolved"]),
                json.dumps(e.get("raw_ids", []), ensure_ascii=False),
                json.dumps(e.get("samples", []), ensure_ascii=False))

    dup_set = {d["dir"] for d in docs if d["duplicate_of"]}
    with (converted / "refs.jsonl").open(encoding="utf-8") as f:
        con.executemany("INSERT INTO refs VALUES(?,?,?,?,?,?,?,?)",
                        [_edge_row(e) for e in map(json.loads, f)
                         if e["from"] not in dup_set])

    for d in docs:
        # duplicates stay in the documents catalog but never in the index —
        # indexing VVPR-SWV-027@B.1 alongside @B doubles every hit and mention
        if not d["searchable"] or d["duplicate_of"]:
            continue
        base = (d["doc_id"], d["revision"], d["dir"], d["doc_type"], d["file_status"])
        # narrative sections from the markdown projection
        md_body = (converted / d["dir"] / "document.md").read_text(encoding="utf-8")
        md_body = md_body.split("---\n", 2)[-1]
        for section, off, text in _section_chunks(md_body):
            if text.strip():
                con.execute(
                    "INSERT INTO chunk_store(doc_id,rev,dir,doc_type,file_status,"
                    "kind,section,locator,text) VALUES(?,?,?,?,?,?,?,?,?)",
                    (*base, "section", section, f"s:{section}#{off}", text))
        # row groups from the canonical row layer
        tdir = converted / d["dir"] / "tables"
        if tdir.exists():
            for tpath in sorted(tdir.glob("table-*.jsonl")):
                rows = [json.loads(line) for line in tpath.open(encoding="utf-8")]
                for row in rows:
                    con.execute(
                        "INSERT INTO rows VALUES(?,?,?,?,?,?,?)",
                        (d["dir"], d["doc_id"], d["revision"], row["t"], row["r"],
                         row["section"], json.dumps(row["cells"], ensure_ascii=False)))
                for i in range(0, len(rows), ROW_GROUP_SIZE):
                    grp = rows[i:i + ROW_GROUP_SIZE]
                    # effective text: vMerge continuation rows inherit their
                    # restart cell's value, so a chunk starting mid-merge still
                    # carries the Requirement-ID it belongs to
                    text = "\n".join(
                        " | ".join((c.get("eff") or c["text"])
                                   for c in row["cells"]
                                   if c.get("eff") or c["text"])
                        for row in grp)
                    if text.strip():
                        con.execute(
                            "INSERT INTO chunk_store(doc_id,rev,dir,doc_type,"
                            "file_status,kind,section,locator,text) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (*base, "rows", grp[0]["section"],
                             f"t:{grp[0]['t']}:r:{grp[0]['r']}-{grp[-1]['r']}", text))

    con.execute("INSERT INTO chunks(rowid, doc_id, section, text) "
                "SELECT id, doc_id, section, text FROM chunk_store")
    con.commit()
    con.close()


# ------------------------------------------------------------- query build

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_.]*")


def fts_match_expr(query: str, mode: str) -> str:
    """Sanitized FTS5 MATCH expression. exact -> phrase; bm25 -> AND of terms."""
    if mode == "exact":
        return '"' + query.replace('"', '""') + '"'
    tokens = _TOKEN_RE.findall(query)
    return " ".join(f'"{t}"' for t in tokens) if tokens else '""'


# Tokens shorter than this are dropped from the OR fallback: matching any
# document containing "t" or "s" turns a nonsense query into 1000+ confident-
# looking hits. An AND query keeps every token (the caller meant them all).
MIN_OR_TOKEN_LEN = 3


def fts_match_expr_or(query: str) -> str | None:
    """OR-of-terms fallback, or None when the query has no substantive token."""
    tokens = [t for t in _TOKEN_RE.findall(query)
              if len(t) >= MIN_OR_TOKEN_LEN or any(c.isdigit() for c in t)]
    return " OR ".join(f'"{t}"' for t in tokens) if tokens else None
