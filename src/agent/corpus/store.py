"""CorpusStore: single facade over converted_md/ artifacts + corpus.db.

All tools depend only on this class. Contracts implemented here:
  - four count semantics (physical_files / non_empty_revisions / logical_ids /
    preferred_ids) -- counts NEVER come from retrieval
  - 4-state revision resolution surfaced with basis/candidates, never silent
  - empty docs kept in catalog (searchable=false), excluded from defaults,
    exclusions disclosed (brief: "Ignore all empty docs")
  - pagination contract: {items, total, next_cursor, is_exhaustive, corpus_version}
  - every content item carries a citation record with locator + evidence span
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from agent.corpus import search as se
from agent.corpus.naming import TYPE_ALIASES, normalize_ref, normalize_title
from agent.corpus.refs import extract_ids, is_requirement_id

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CORPUS_DIR = Path(os.environ.get(
    "MEDAI_CORPUS_DIR", ROOT / "medAIdata" / "converted_md"))

SPAN_CHARS = 300
READ_BUDGET_CHARS = 6000
BIG_DOC_WORDS = 3000


class CorpusStore:
    def __init__(self, corpus_dir: Path | str | None = None):
        self.dir = Path(corpus_dir) if corpus_dir else DEFAULT_CORPUS_DIR
        mpath = self.dir / "manifest.json"
        if not mpath.exists():
            raise FileNotFoundError(
                f"corpus artifacts missing at {self.dir} — "
                "run: uv run python scripts/build_corpus.py")
        self.manifest = json.loads(mpath.read_text())
        self.stats = json.loads((self.dir / "stats.json").read_text())
        self.corpus_version = self.manifest["corpus_version"]
        self.docs = self.manifest["documents"]          # physical files
        self.rollups = self.manifest["doc_ids"]         # logical IDs
        self._by_dir = {d["dir"]: d for d in self.docs}
        self._by_id: dict[str, list[dict]] = {}
        for d in self.docs:
            self._by_id.setdefault(d["doc_id"], []).append(d)
        self._cite_n = 0
        self._db: sqlite3.Connection | None = None
        self.db_path = self.dir / "corpus.db"

    # ------------------------------------------------------------- index
    def build(self, force: bool = False) -> None:
        if force or not self._index_fresh():
            se.build_index(self.db_path, self.dir, self.manifest)
            self._db = None

    def _index_fresh(self) -> bool:
        if not self.db_path.exists():
            return False
        try:
            con = sqlite3.connect(self.db_path)
            v = con.execute("SELECT value FROM meta WHERE key='corpus_version'"
                            ).fetchone()
            con.close()
            return bool(v) and v[0] == self.corpus_version
        except sqlite3.Error:
            return False

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            self.build()
            # LangGraph executes tool calls on worker threads; this connection is
            # read-only after build, so cross-thread sharing is safe.
            self._db = sqlite3.connect(self.db_path, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
        return self._db

    # ---------------------------------------------------------- citations
    def _cite(self, doc: dict, locator: str, span: str) -> dict:
        self._cite_n += 1
        span = span[:SPAN_CHARS]
        return {
            "citation_id": f"c{self._cite_n}",
            "corpus_version": self.corpus_version,
            "doc_id": doc["doc_id"], "rev": doc["revision"],
            "status": doc["file_status"],
            "locator": locator,
            "evidence_span": span,
            "content_hash": "sha1:" + hashlib.sha1(span.encode()).hexdigest()[:12],
        }

    # ------------------------------------------------------------ catalog
    def _match_type(self, doc_type: str | None) -> str | None:
        if not doc_type:
            return None
        q = doc_type.strip().lower()
        for t in TYPE_ALIASES:
            if q == t.lower():
                return t
        for t, aliases in TYPE_ALIASES.items():
            if any(q == a or q in a or a in q for a in aliases):
                return t
        return doc_type.upper()  # pass through; may match nothing

    @staticmethod
    def _title_match(query: str, doc: dict) -> bool:
        qt = normalize_title(query).split()
        tt = normalize_title(doc["title"] + " " + doc["doc_id"]).split()
        if not qt:
            return True
        hit = 0
        for q in qt:
            if any(q in t or difflib.SequenceMatcher(None, q, t).ratio() >= 0.85
                   for t in tt):
                hit += 1
        return hit == len(qt)

    def _counts(self, scope: list[dict]) -> dict:
        ids = {d["doc_id"] for d in scope}
        ne_ids = {d["doc_id"] for d in scope if not d["empty"]}
        pref = {i for i in ids
                if self.rollups[i]["resolution"]["state"] != "all_obsolete"} & ne_ids
        return {"physical_files": len(scope),
                "non_empty_revisions": len([d for d in scope if not d["empty"]]),
                "logical_ids": len(ids),
                "preferred_ids": len(pref)}

    def list(self, doc_type: str | None = None, title_query: str | None = None,
             status: str = "preferred", include_all: bool = False,
             limit: int = 200, cursor: str | None = None) -> dict:
        t = self._match_type(doc_type)
        scope = [d for d in self.docs
                 if (t is None or d["doc_type"] == t)
                 and (title_query is None or self._title_match(title_query, d))]
        counts = self._counts(scope)
        excluded = {
            "empty_files": len([d for d in scope if d["empty"]]),
            "obsolete_files": len([d for d in scope if d["file_status"] == "obsolete"]),
            "duplicate_files": len([d for d in scope if d["duplicate_of"]]),
            "all_obsolete_ids": sorted(
                i for i in {d["doc_id"] for d in scope}
                if self.rollups[i]["resolution"]["state"] == "all_obsolete"),
        }

        if include_all or status == "any":
            items = [self._file_item(d) for d in scope]
        elif status == "obsolete":
            items = [self._file_item(d) for d in scope if d["file_status"] == "obsolete"]
        else:  # preferred view: one entry per logical ID
            items = []
            for did in sorted({d["doc_id"] for d in scope}):
                res = self.rollups[did]["resolution"]
                files = self._by_id[did]
                if res["state"] == "all_obsolete":
                    continue  # disclosed via excluded.all_obsolete_ids
                if all(f["empty"] for f in files):
                    continue  # disclosed via excluded.empty_files
                items.append({
                    "doc_id": did,
                    "title": (self._preferred_file(did) or files[0])["title"],
                    "resolution_state": res["state"],
                    "preferred_rev": res["preferred_rev"],
                    "candidates": res["candidates"],
                    "basis": res["basis"],
                    "revisions": [{"rev": f["revision"], "status": f["file_status"],
                                   "signed": f["signed"], "empty": f["empty"]}
                                  for f in sorted(files, key=lambda x: x["revision"])],
                })

        off = int(cursor.split(":")[1]) if cursor else 0
        page = items[off:off + limit]
        out = {"counts": counts, "count_semantics":
                   "physical_files=every .docx; non_empty_revisions=files with body "
                   "text; logical_ids=distinct doc IDs; preferred_ids=IDs with a "
                   "non-obsolete, non-empty revision",
               "excluded_by_default": excluded,
               "items": page, "total": len(items),
               "next_cursor": f"o:{off + limit}" if off + limit < len(items) else None,
               "is_exhaustive": off + len(page) >= len(items),
               "corpus_version": self.corpus_version}
        if not doc_type and not title_query:
            out["per_type"] = self.stats["per_type"]
        return out

    def _file_item(self, d: dict) -> dict:
        return {"doc_id": d["doc_id"], "rev": d["revision"], "title": d["title"],
                "status": d["file_status"], "signed": d["signed"],
                "empty": d["empty"], "duplicate_of": d["duplicate_of"],
                "sw_version": d["sw_version"]}

    def _preferred_file(self, doc_id: str) -> dict | None:
        res = self.rollups[doc_id]["resolution"]
        rev = res["preferred_rev"] or (res["candidates"][0] if res["candidates"] else None)
        if res["state"] == "all_obsolete":
            rev = res["candidates"][-1]  # highest-letter obsolete file
        for f in self._by_id[doc_id]:
            if f["revision"] == rev and not f["duplicate_of"]:
                return f
        return None

    def resolve(self, ref: str) -> dict:
        rid = normalize_ref(ref)
        if rid in self.rollups:
            res = self.rollups[rid]["resolution"]
            return {"found": True, "doc_id": rid, "resolution": res,
                    "files": [self._file_item(f) for f in self._by_id[rid]],
                    "corpus_version": self.corpus_version}
        # fuzzy: score every logical ID by title-token + id similarity
        qt = normalize_title(ref).split()
        scored = []
        for did, files in self._by_id.items():
            tt = normalize_title(files[0]["title"] + " " + did).split()
            if qt:
                s = sum(max((difflib.SequenceMatcher(None, q, t).ratio()
                             for t in tt), default=0) for q in qt) / len(qt)
            else:
                s = 0.0
            s = max(s, difflib.SequenceMatcher(None, rid, did).ratio())
            scored.append((round(s, 3), did, files[0]["title"]))
        scored.sort(reverse=True)
        return {"found": False, "query": ref, "normalized": rid,
                "candidates": [{"doc_id": d, "title": t, "score": s}
                               for s, d, t in scored[:5]],
                "note": "no exact catalog match; candidates ranked by similarity — "
                        "if none fit, the document is not in this corpus snapshot",
                "corpus_version": self.corpus_version}

    # ------------------------------------------------------------- search
    def search(self, query: str, mode: str = "bm25", doc_type: str | None = None,
               include_obsolete: bool = False, cursor: str | None = None,
               limit: int = 10) -> dict:
        t = self._match_type(doc_type)
        where, params = ["cs.file_status != 'orphan'"], []
        if not include_obsolete:
            where.append("cs.file_status = 'not_marked_obsolete'")
        if t:
            where.append("cs.doc_type = ?")
            params.append(t)
        cond = " AND ".join(where)
        off = int(cursor.split(":")[1]) if cursor else 0

        def run(match: str):
            sql = (f"SELECT cs.doc_id, cs.rev, cs.file_status, cs.kind, cs.section, "
                   f"cs.locator, cs.dir, snippet(chunks, 2, '[', ']', ' … ', 20) AS snip, "
                   f"bm25(chunks) AS rank FROM chunks "
                   f"JOIN chunk_store cs ON cs.id = chunks.rowid "
                   f"WHERE chunks MATCH ? AND {cond} "
                   f"ORDER BY rank LIMIT ? OFFSET ?")
            total = self.db.execute(
                f"SELECT count(*) FROM chunks JOIN chunk_store cs ON cs.id=chunks.rowid "
                f"WHERE chunks MATCH ? AND {cond}", [match, *params]).fetchone()[0]
            rows = self.db.execute(sql, [match, *params, limit, off]).fetchall()
            return total, rows

        try:
            total, rows = run(se.fts_match_expr(query, mode))
            if total == 0 and mode == "bm25":
                total, rows = run(se.fts_match_expr_or(query))
        except sqlite3.OperationalError:
            total, rows = 0, []
        if total == 0:  # exact-string fallback for odd punctuation
            like = f"%{query}%"
            total = self.db.execute(
                f"SELECT count(*) FROM chunk_store cs WHERE cs.text LIKE ? AND {cond}",
                [like, *params]).fetchone()[0]
            rows = self.db.execute(
                f"SELECT cs.*, NULL AS snip, 0 AS rank FROM chunk_store cs "
                f"WHERE cs.text LIKE ? AND {cond} LIMIT ? OFFSET ?",
                [like, *params, limit, off]).fetchall()

        items = []
        for r in rows:
            doc = self._by_dir[r["dir"]]
            snip = r["snip"] or self._window(r["dir"], r["locator"], query)
            items.append({"doc_id": r["doc_id"], "rev": r["rev"],
                          "status": r["file_status"], "kind": r["kind"],
                          "section": r["section"], "snippet": snip,
                          "citation": self._cite(doc, r["locator"], snip)})
        return {"items": items, "total": total,
                "next_cursor": f"o:{off + limit}" if off + limit < total else None,
                "is_exhaustive": off + len(items) >= total,
                "corpus_version": self.corpus_version,
                "note": "search is for FINDING passages — counts/enumeration must "
                        "come from list_documents"}

    def _window(self, dir_: str, locator: str, query: str) -> str:
        row = self.db.execute(
            "SELECT text FROM chunk_store WHERE dir=? AND locator=?",
            (dir_, locator)).fetchone()
        if not row:
            return ""
        text = row["text"]
        i = text.lower().find(query.lower())
        return text[max(0, i - 80):i + 200] if i >= 0 else text[:200]

    # --------------------------------------------------------------- read
    def read(self, doc_id: str, rev: str | None = None, locator: str | None = None,
             cursor: str | None = None) -> dict:
        rid = normalize_ref(doc_id)
        if rid not in self.rollups:
            return {"error": f"{rid} is not a doc ID in this corpus snapshot",
                    "resolve": self.resolve(doc_id)}
        res = self.rollups[rid]["resolution"]
        warnings = []
        if rev:
            file = next((f for f in self._by_id[rid]
                         if f["revision"] == rev.upper() and not f["duplicate_of"]), None)
            if file is None:
                return {"error": f"{rid} has no revision {rev.upper()} on file",
                        "revisions_on_file": sorted(f["revision"] for f in self._by_id[rid]),
                        "resolution": res,
                        "hint": "revisions absent as files may still appear in "
                                "revision-history tables (get_revision_history)"}
        else:
            file = self._preferred_file(rid)
            if res["state"] == "ambiguous":
                warnings.append(f"revision ambiguous — candidates {res['candidates']}; "
                                f"reading {file['revision']}. {res['basis']}")
            elif res["state"] == "all_obsolete":
                warnings.append("ALL revisions of this document are marked Obsolete; "
                                f"reading highest-letter obsolete rev {file['revision']}")
        if file["file_status"] == "obsolete":
            warnings.append(f"rev {file['revision']} is marked Obsolete in the filename")
        if file["empty"]:
            return {"doc_id": rid, "rev": file["revision"], "title": file["title"],
                    "status": file["file_status"],
                    "warnings": warnings + ["document body is EMPTY — it exists only "
                                            "as a filename; no content to read"],
                    "items": [], "corpus_version": self.corpus_version}

        out = {"doc_id": rid, "rev": file["revision"], "title": file["title"],
               "status": file["file_status"], "warnings": warnings,
               "corpus_version": self.corpus_version}
        if locator is None:
            out["section_map"] = self._section_map(file)
            if file["word_count"] > BIG_DOC_WORDS and cursor is None:
                out["items"] = []
                out["note"] = (f"large document ({file['word_count']} words) — pick a "
                               "section ('s:<heading>') or table ('t:<n>') locator, "
                               "or pass cursor 'b:0' to page linearly")
                return out
            return self._read_linear(file, out, cursor)
        if locator.startswith("t:"):
            return self._read_table(file, out, locator, cursor)
        return self._read_section(file, out, locator, cursor)

    def _md_body(self, file: dict) -> str:
        md = (self.dir / file["dir"] / "document.md").read_text()
        return md.split("---\n", 2)[-1]

    def _section_map(self, file: dict) -> list:
        secs = [{"locator": f"s:{h}", "heading": h}
                for h in self._headings(file)]
        for tm in file["tables"]:
            secs.append({"locator": f"t:{tm['t']}", "table": tm["t"],
                         "section": tm["section"], "rows": tm["rows_kept"]})
        return secs

    def _headings(self, file: dict) -> list[str]:
        return [ln.lstrip("# ").strip() for ln in self._md_body(file).splitlines()
                if ln.startswith("#")]

    def _read_linear(self, file: dict, out: dict, cursor: str | None) -> dict:
        blocks = [b for b in self._md_body(file).split("\n\n") if b.strip()]
        off = int(cursor.split(":")[1]) if cursor else 0
        items, used = [], 0
        i = off
        while i < len(blocks) and used < READ_BUDGET_CHARS:
            b = blocks[i]
            items.append({"locator": f"b:{i}", "text": b,
                          "citation": self._cite(file, f"b:{i}", b)})
            used += len(b)
            i += 1
        out.update({"items": items, "total": len(blocks),
                    "next_cursor": f"b:{i}" if i < len(blocks) else None,
                    "is_exhaustive": i >= len(blocks)})
        return out

    def _read_section(self, file: dict, out: dict, locator: str,
                      cursor: str | None) -> dict:
        want = locator[2:].split("#")[0].strip().lower()
        lines, cur, keep = self._md_body(file).splitlines(), "", []
        for ln in lines:
            if ln.startswith("#"):
                cur = ln.lstrip("# ").strip()
                continue
            if want in cur.lower() and ln.strip() and not ln.startswith("|"):
                keep.append((cur, ln.strip()))
        off = int(cursor.split(":")[1]) if cursor else 0
        items, used, i = [], 0, off
        while i < len(keep) and used < READ_BUDGET_CHARS:
            sec, text = keep[i]
            loc = f"s:{sec}#{i}"
            items.append({"locator": loc, "section": sec, "text": text,
                          "citation": self._cite(file, loc, text)})
            used += len(text)
            i += 1
        out.update({"items": items, "total": len(keep),
                    "next_cursor": f"p:{i}" if i < len(keep) else None,
                    "is_exhaustive": i >= len(keep)})
        return out

    def _read_table(self, file: dict, out: dict, locator: str,
                    cursor: str | None) -> dict:
        parts = locator.split(":")
        tno = int(parts[1])
        r0, r1 = 0, 10 ** 9
        if len(parts) >= 4:
            rng = parts[3].split("-")
            r0, r1 = int(rng[0]), int(rng[-1])
        if cursor:
            r0 = int(cursor.split(":")[1])
        rows = self.db.execute(
            "SELECT t, r, section, cells FROM rows WHERE dir=? AND t=? AND r BETWEEN ? "
            "AND ? ORDER BY r", (file["dir"], tno, r0, r1)).fetchall()
        items, used = [], 0
        last_r = r0
        for row in rows:
            if used >= READ_BUDGET_CHARS:
                break
            cells = json.loads(row["cells"])
            text = " | ".join(c["text"] for c in cells if c["text"])
            loc = f"t:{row['t']}:r:{row['r']}"
            items.append({"locator": loc, "section": row["section"], "row": row["r"],
                          "cells": cells, "citation": self._cite(file, loc, text)})
            used += len(text)
            last_r = row["r"]
        total = self.db.execute(
            "SELECT count(*) FROM rows WHERE dir=? AND t=?",
            (file["dir"], tno)).fetchone()[0]
        done = len(items) == len(rows)
        out.update({"items": items, "total": total,
                    "next_cursor": None if done else f"r:{last_r + 1}",
                    "is_exhaustive": done and r1 >= 10 ** 9 and r0 == 0})
        return out

    # ------------------------------------------------------ P1: revisions
    def revision_history(self, doc_id: str) -> dict:
        rid = normalize_ref(doc_id)
        if rid not in self.rollups:
            return {"error": f"{rid} not in corpus", "resolve": self.resolve(doc_id)}
        files = [self._file_item(f) for f in self._by_id[rid]]
        history, seen = [], {}
        rows = self.db.execute(
            "SELECT dir, t, r, section, cells FROM rows WHERE doc_id=?", (rid,)
        ).fetchall()
        # A row only counts as revision history if its table is a history/signoff
        # table — otherwise FMEA severity letters ('D | NEGLIGIBLE ...') false-match.
        HIST = ("revision history", "approvals", "dco")
        hist_tables = set()
        for row in rows:
            key = (row["dir"], row["t"])
            if key in hist_tables:
                continue
            blob = (row["section"] + " " +
                    " ".join(c["text"] for c in json.loads(row["cells"]))).lower()
            if "signoff" in row["section"].lower() or any(h in blob for h in HIST):
                hist_tables.add(key)
        for row in rows:
            if (row["dir"], row["t"]) not in hist_tables:
                continue
            cells = json.loads(row["cells"])
            texts = [c["text"] for c in cells]
            if (len(texts) >= 2 and len(texts[0]) == 1 and texts[0].isalpha()
                    and texts[0].isupper() and len(texts[1]) > 5):
                rev, desc = texts[0], texts[1]
                extra = " | ".join(t for t in texts[2:] if t)
                if rev not in seen or len(desc) > len(seen[rev]["description"]):
                    doc = self._by_dir[row["dir"]]
                    entry = {"rev": rev, "description": desc, "extra": extra,
                             "refs": sorted(set(extract_ids(desc + " " + extra))),
                             "citation": self._cite(
                                 doc, f"t:{row['t']}:r:{row['r']}", desc)}
                    seen[rev] = entry
        history = sorted(seen.values(), key=lambda e: e["rev"])
        on_file = {f["rev"] for f in files}
        ghost = [e["rev"] for e in history if e["rev"] not in on_file]
        return {"doc_id": rid, "files_on_disk": files,
                "resolution": self.rollups[rid]["resolution"],
                "history_rows": history,
                "revisions_only_in_history": ghost,
                "note": ("revision-history tables record change descriptions even for "
                         "revisions whose files are absent" if ghost else None),
                "corpus_version": self.corpus_version}

    # ---------------------------------------------------------- P1: trace
    def trace(self, ref: str, direction: str = "both") -> dict:
        rid = normalize_ref(ref) if not is_requirement_id(ref.strip()) else ref.strip()
        out: dict = {"id": rid, "corpus_version": self.corpus_version}
        if rid in self.rollups:
            out["target"] = {"kind": "document", "resolution":
                             self.rollups[rid]["resolution"],
                             "files": [self._file_item(f) for f in self._by_id[rid]]}
        elif is_requirement_id(rid):
            out["target"] = {"kind": "requirement_id"}
        else:
            out["target"] = {"kind": "DANGLING",
                             "note": "referenced in the corpus but no file exists"}
        if direction in ("out", "both") and rid in self.rollups:
            rows = self.db.execute(
                "SELECT to_id, sum(n) AS n, max(resolved) AS resolved FROM refs "
                "WHERE from_doc=? GROUP BY to_id ORDER BY n DESC", (rid,)).fetchall()
            out["outgoing"] = [self._edge(r["to_id"], r["n"], r["resolved"])
                               for r in rows]
            out["outgoing_dangling"] = sorted(
                r["to_id"] for r in rows
                if not r["resolved"] and not is_requirement_id(r["to_id"]))
        if direction in ("in", "both"):
            rows = self.db.execute(
                "SELECT from_doc, from_rev, sum(n) AS n FROM refs WHERE to_id=? "
                "GROUP BY from_doc, from_rev ORDER BY n DESC", (rid,)).fetchall()
            out["incoming"] = [{"from_doc": r["from_doc"], "rev": r["from_rev"],
                                "mentions": r["n"]} for r in rows]
        return out

    def _edge(self, to_id: str, n: int, resolved: int) -> dict:
        e: dict = {"to_id": to_id, "mentions": n}
        if resolved:
            res = self.rollups[to_id]["resolution"]
            e["status"] = {"resolution": res["state"],
                           "preferred_rev": res["preferred_rev"],
                           "files": [{"rev": f["revision"], "status": f["file_status"],
                                      "empty": f["empty"]}
                                     for f in self._by_id[to_id]]}
        elif is_requirement_id(to_id):
            e["status"] = "requirement-id namespace"
        else:
            e["status"] = "DANGLING — referenced but no file in corpus"
        return e

    # --------------------------------------------------- eval-side checks
    def locator_valid(self, citation: dict) -> bool:
        did, rev, loc = citation["doc_id"], citation["rev"], citation["locator"]
        file = next((f for f in self._by_id.get(did, [])
                     if f["revision"] == rev), None)
        if file is None:
            return False
        if loc.startswith("t:"):
            parts = loc.split(":")
            q = self.db.execute(
                "SELECT 1 FROM rows WHERE dir=? AND t=? AND r=?",
                (file["dir"], int(parts[1]), int(parts[3].split("-")[0]))).fetchone()
            return q is not None
        if loc.startswith(("s:", "b:")):
            return not file["empty"]
        return False
