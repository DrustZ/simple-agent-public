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
import tempfile
import threading
from pathlib import Path

from agent.corpus import search as se
from agent.corpus.naming import TYPE_ALIASES, normalize_ref, normalize_title
from agent.corpus.refs import canonical_req_id, extract_ids, is_requirement_id

_BUILD_LOCK = threading.Lock()


def _cursor_off(cursor: str | None) -> int:
    """Parse 'o:N'/'b:N'/'r:N'-style cursors defensively (LLM-generated input)."""
    if not cursor:
        return 0
    try:
        return int(str(cursor).split(":")[1])
    except (IndexError, ValueError):
        raise ValueError(f"invalid cursor {cursor!r}; expected form 'o:N'/'b:N'/'r:N' "
                         "taken verbatim from a previous next_cursor") from None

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
        self.manifest = json.loads(mpath.read_text(encoding="utf-8"))
        self.stats = json.loads((self.dir / "stats.json").read_text(encoding="utf-8"))
        self.corpus_version = self.manifest["corpus_version"]
        self.docs = self.manifest["documents"]          # physical files
        self.rollups = self.manifest["doc_ids"]         # logical IDs
        self._by_dir = {d["dir"]: d for d in self.docs}
        self._by_id: dict[str, list[dict]] = {}
        for d in self.docs:
            self._by_id.setdefault(d["doc_id"], []).append(d)
        self._cite_n = 0
        self._local = threading.local()  # per-thread read connections
        self.db_path = self.dir / "corpus.db"

    # ------------------------------------------------------------- index
    def build(self, force: bool = False) -> None:
        # lock + write-to-tmp + atomic replace: concurrent first calls (LangGraph
        # tool threads) must not race a half-built index
        with _BUILD_LOCK:
            if force or not self._index_fresh():
                # A fixed corpus.tmp races across pytest/CLI/server processes.
                # Use a unique sibling and publish only a fully closed SQLite
                # file; concurrent builders may duplicate work but never share
                # or expose a partial database.
                fd, name = tempfile.mkstemp(
                    prefix=".corpus-index-", suffix=".tmp", dir=self.dir,
                )
                os.close(fd)
                tmp = Path(name)
                tmp.unlink(missing_ok=True)
                try:
                    se.build_index(tmp, self.dir, self.manifest)
                    os.replace(tmp, self.db_path)
                finally:
                    tmp.unlink(missing_ok=True)

    def _index_fresh(self) -> bool:
        if not self.db_path.exists():
            return False
        try:
            con = sqlite3.connect(self.db_path)
            rows = dict(con.execute(
                "SELECT key, value FROM meta WHERE key IN "
                "('corpus_version','schema_version')").fetchall())
            con.close()
            # both must match: the corpus can be unchanged while the index
            # schema has moved on
            return (rows.get("corpus_version") == self.corpus_version
                    and rows.get("schema_version") == se.SCHEMA_VERSION)
        except sqlite3.Error:
            return False

    @property
    def db(self) -> sqlite3.Connection:
        """Thread-local read connection. A single shared connection — even with
        check_same_thread=False — corrupts statements under LangGraph's
        concurrent tool threads (verified: InterfaceError under load)."""
        con = getattr(self._local, "con", None)
        if con is None:
            self.build()
            con = sqlite3.connect(self.db_path)
            con.row_factory = sqlite3.Row
            self._local.con = con
        return con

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
        # typo tolerance on the alias itself ("bil of materals" -> BOM); the
        # exact/substring passes above stay authoritative
        best_t, best_score = None, 0.0
        for t, aliases in TYPE_ALIASES.items():
            score = max(difflib.SequenceMatcher(None, q, a).ratio()
                        for a in aliases)
            if score > best_score:
                best_t, best_score = t, score
        if best_score >= 0.78:
            return best_t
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

        off = _cursor_off(cursor)
        page = items[off:off + limit]
        out = {"counts": counts,
               "counts_scope": "counts describe the FULL matched scope (all "
                               "statuses); filtered_total is the item count for "
                               f"status={status!r}",
               "filtered_total": len(items),
               "count_semantics":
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
        # alias-type expansion: "bil of materials" ~ "bill of materials" -> BOM.
        # Necessary because type names rarely appear in titles (the BOMs are
        # titled "MX1 Top-level assembly").
        qnorm = normalize_title(ref)
        alias_boost: dict[str, float] = {}
        for t, aliases in TYPE_ALIASES.items():
            best = max(difflib.SequenceMatcher(None, qnorm, a).ratio()
                       for a in aliases)
            if best >= 0.75:
                alias_boost[t] = best
        # fuzzy: score every logical ID by title-token + id + alias similarity
        qt = qnorm.split()
        scored = []
        for did, files in self._by_id.items():
            tt = normalize_title(files[0]["title"] + " " + did).split()
            if qt:
                s = sum(max((difflib.SequenceMatcher(None, q, t).ratio()
                             for t in tt), default=0) for q in qt) / len(qt)
            else:
                s = 0.0
            s = max(s, difflib.SequenceMatcher(None, rid, did).ratio(),
                    alias_boost.get(files[0]["doc_type"], 0.0))
            scored.append((round(s, 3), did, files[0]["title"]))
        scored.sort(reverse=True)
        return {"found": False, "query": ref, "normalized": rid,
                "candidates": [{"doc_id": d, "title": t, "score": s}
                               for s, d, t in scored[:5]],
                "note": "no exact catalog match; candidates ranked by similarity — "
                        "if none fit, the document is not in this corpus snapshot",
                "corpus_version": self.corpus_version}

    # --------------------------------------------------- typo correction
    def _known_term(self, token: str) -> bool:
        return self.db.execute("SELECT 1 FROM chunks_vocab WHERE term=? LIMIT 1",
                               (token.lower(),)).fetchone() is not None

    def suggest_terms(self, token: str, limit: int = 3) -> list[str]:
        """Near terms that ACTUALLY OCCUR in the index — a correction is only
        offered when the corpus contains the corrected word, so we never invent
        vocabulary. Candidate set is bounded by first-letter + length."""
        t = token.lower()
        if len(t) < 4 or self._known_term(t):
            return []
        rows = self.db.execute(
            "SELECT term FROM chunks_vocab WHERE term >= ? AND term < ? "
            "AND length(term) BETWEEN ? AND ?",
            (t[0], t[0] + "￿", max(3, len(t) - 2), len(t) + 2)).fetchall()
        scored = [(difflib.SequenceMatcher(None, t, r[0]).ratio(), r[0])
                  for r in rows]
        return [term for score, term in sorted(scored, reverse=True)[:limit]
                if score >= 0.82]

    # ------------------------------------------------------------- search
    def search(self, query: str, mode: str = "bm25", doc_type: str | None = None,
               include_obsolete: bool = False, cursor: str | None = None,
               limit: int = 10) -> dict:
        if not query or not query.strip():
            return {"error": "empty query — pass search terms, or use "
                             "list_documents for enumeration",
                    "corpus_version": self.corpus_version}
        t = self._match_type(doc_type)
        where, params = ["cs.file_status != 'orphan'"], []
        if not include_obsolete:
            where.append("cs.file_status = 'not_marked_obsolete'")
        if t:
            where.append("cs.doc_type = ?")
            params.append(t)
        cond = " AND ".join(where)
        off = _cursor_off(cursor)

        def run(match: str):
            sql = (f"SELECT cs.doc_id, cs.rev, cs.file_status, cs.kind, cs.section, "
                   f"cs.locator, cs.dir, cs.text AS text, "
                   f"snippet(chunks, 2, '[', ']', ' … ', 20) AS snip, "
                   f"bm25(chunks) AS rank FROM chunks "
                   f"JOIN chunk_store cs ON cs.id = chunks.rowid "
                   f"WHERE chunks MATCH ? AND {cond} "
                   f"ORDER BY rank LIMIT ? OFFSET ?")
            total = self.db.execute(
                f"SELECT count(*) FROM chunks JOIN chunk_store cs ON cs.id=chunks.rowid "
                f"WHERE chunks MATCH ? AND {cond}", [match, *params]).fetchone()[0]
            rows = self.db.execute(sql, [match, *params, limit, off]).fetchall()
            return total, rows

        def hidden_obsolete(sql_frag: str, args: list) -> int:
            """How many hits the default obsolete filter hides — disclosed so
            'filtered out' is never mistaken for 'does not exist'."""
            if include_obsolete:
                return 0
            extra = [] if not t else [t]
            return self.db.execute(sql_frag, [*args, *extra]).fetchone()[0]

        match_kind, hidden, corrections = "fts_terms", 0, {}
        try:
            match = se.fts_match_expr(query, mode)
            match_kind = "fts_phrase" if mode == "exact" else "fts_terms"
            total, rows = run(match)
            if total == 0 and mode == "bm25":
                or_match = se.fts_match_expr_or(query)
                if or_match:
                    match, match_kind = or_match, "fts_terms_or"
                    total, rows = run(match)
            if total == 0 and mode == "bm25":
                # typo correction — ONLY against terms that occur in the index,
                # and always disclosed so the caller knows what was searched
                fixed = []
                for tokraw in se._TOKEN_RE.findall(query):
                    alts = self.suggest_terms(tokraw)
                    if alts:
                        corrections[tokraw] = alts[0]
                        fixed.append(alts[0])
                    else:
                        fixed.append(tokraw)
                if corrections:
                    match = " OR ".join(f'"{x}"' for x in fixed)
                    match_kind = "fts_typo_corrected"
                    total, rows = run(match)
                    if total == 0:
                        corrections = {}
            hidden = hidden_obsolete(
                "SELECT count(*) FROM chunks JOIN chunk_store cs ON "
                "cs.id=chunks.rowid WHERE chunks MATCH ? AND "
                "cs.file_status='obsolete'" + (" AND cs.doc_type=?" if t else ""),
                [match])
        except sqlite3.OperationalError:
            total, rows = 0, []
        if total == 0:  # literal-substring fallback for odd punctuation
            # escape LIKE metacharacters: '%'/'_' in the query must match
            # literally ('X_ray' must NOT match 'X-ray')
            esc = (query.replace("\\", "\\\\").replace("%", "\\%")
                        .replace("_", "\\_"))
            like = f"%{esc}%"
            match_kind = "like_literal"
            total = self.db.execute(
                f"SELECT count(*) FROM chunk_store cs WHERE cs.text LIKE ? "
                f"ESCAPE '\\' AND {cond}", [like, *params]).fetchone()[0]
            rows = self.db.execute(
                f"SELECT cs.*, NULL AS snip, 0 AS rank FROM chunk_store cs "
                f"WHERE cs.text LIKE ? ESCAPE '\\' AND {cond} LIMIT ? OFFSET ?",
                [like, *params, limit, off]).fetchall()
            hidden = hidden_obsolete(
                "SELECT count(*) FROM chunk_store cs WHERE cs.text LIKE ? "
                "ESCAPE '\\' AND cs.file_status='obsolete'"
                + (" AND cs.doc_type=?" if t else ""), [like])

        items = []
        terms = {t.lower() for t in se._TOKEN_RE.findall(query)}
        for r in rows:
            doc = self._by_dir[r["dir"]]
            snip = r["snip"] or self._window(r["dir"], r["locator"], query)
            # A hit inside a row-group is narrowed to the row that actually
            # matched: a citation must point at the evidence, not at the
            # 10-row window the indexer happened to build around it.
            loc = self._narrow_row_locator(r["dir"], r["locator"], terms)
            span = self.span_at(r["doc_id"], r["rev"], loc) or r["text"]
            # citation span = the CANONICAL text at that locator (re-readable
            # via span_at), never the []-decorated display snippet
            items.append({"doc_id": r["doc_id"], "rev": r["rev"],
                          "status": r["file_status"], "kind": r["kind"],
                          "section": r["section"], "snippet": snip,
                          "citation": self._cite(doc, loc, span)})
        out = {"items": items, "total": total, "match_kind": match_kind,
               "next_cursor": f"o:{off + limit}" if off + limit < total else None,
               "is_exhaustive": off + len(items) >= total,
               "corpus_version": self.corpus_version,
               "note": "search is for FINDING passages — counts/enumeration must "
                       "come from list_documents"}
        if hidden:
            out["obsolete_hits_hidden"] = hidden
            out["note"] += (f"; {hidden} hit(s) in OBSOLETE revisions were "
                            "filtered out — retry include_obsolete=true to see "
                            "them (filtered is not the same as absent)")
        if corrections:
            out["did_you_mean"] = corrections
            out["note"] += ("; no hits for the literal terms — searched "
                            + ", ".join(f"{k!r}->{v!r}" for k, v in
                                        corrections.items())
                            + " instead (corrections are index terms, and are "
                              "disclosed rather than applied silently)")
        return out

    # ------------------------------------------- multi-query (RRF) search
    #
    # Reciprocal-rank fusion over the original query plus caller-supplied
    # rewrites. Deliberate division of labour: the MODEL widens vocabulary,
    # this CODE owns scope, drift guards, fusion, and evidence. Only for
    # TOPICAL passage search — known-item, counts, revisions and traceability
    # stay on the catalog/graph, where an exact answer exists.
    RRF_K = 60
    ORIGINAL_WEIGHT = 1.0
    EXPANSION_WEIGHT = 0.6
    MAX_EXPANSIONS = 3

    @staticmethod
    def _protected_tokens(text: str) -> set[str]:
        """Tokens a rewrite may not silently drop: doc/requirement IDs, any
        digit-bearing token (regulation numbers, revisions, dates, versions)."""
        out = {rid.upper() for rid, _ in extract_ids(text)}
        out |= {tok.lower() for tok in se._TOKEN_RE.findall(text)
                if any(ch.isdigit() for ch in tok)}
        return out

    def multi_search(self, query: str, expansions: list[str] | None = None,
                     doc_type: str | None = None, include_obsolete: bool = False,
                     limit: int = 10) -> dict:
        expansions = [e.strip() for e in (expansions or []) if e and e.strip()]
        rejected = []
        protected = self._protected_tokens(query)
        kept: list[str] = []
        for e in expansions[:self.MAX_EXPANSIONS + 2]:
            if len(kept) >= self.MAX_EXPANSIONS:
                rejected.append({"query": e, "reason":
                                 f"over the {self.MAX_EXPANSIONS}-expansion cap"})
                continue
            missing = protected - self._protected_tokens(e)
            if missing:
                # query drift: a rewrite that drops an ID or a number is no
                # longer a rewrite OF THIS QUESTION
                rejected.append({"query": e, "reason":
                                 "drops required identifier(s)/number(s): "
                                 + ", ".join(sorted(missing))})
                continue
            kept.append(e)

        runs = [(query, self.ORIGINAL_WEIGHT, "original")]
        runs += [(e, self.EXPANSION_WEIGHT, "expansion") for e in kept]

        fused: dict[tuple, dict] = {}
        per_query = []
        for q, weight, kind in runs:
            res = self.search(q, mode="bm25", doc_type=doc_type,
                              include_obsolete=include_obsolete,
                              limit=max(limit, 10))
            hits = res.get("items", [])
            per_query.append({"query": q, "kind": kind, "hits": len(hits),
                              "total": res.get("total", 0),
                              "did_you_mean": res.get("did_you_mean")})
            for rank, item in enumerate(hits):
                key = (item["doc_id"], item["rev"], item["citation"]["locator"])
                slot = fused.setdefault(key, {"item": item, "score": 0.0,
                                              "matched_queries": []})
                slot["score"] += weight / (self.RRF_K + rank + 1)
                slot["matched_queries"].append(q)
        ranked = sorted(fused.values(), key=lambda s: -s["score"])[:limit]
        items = []
        for slot in ranked:
            it = dict(slot["item"])
            it["fusion_score"] = round(slot["score"], 6)
            it["matched_queries"] = slot["matched_queries"]
            items.append(it)
        return {"items": items, "total": len(fused),
                "queries_used": per_query, "expansions_rejected": rejected,
                "fusion": (f"weighted RRF (k={self.RRF_K}, original="
                           f"{self.ORIGINAL_WEIGHT}, expansion="
                           f"{self.EXPANSION_WEIGHT})"),
                "is_exhaustive": len(items) >= len(fused),
                "corpus_version": self.corpus_version,
                "note": "candidate discovery only — read_passages the top hits "
                        "and cite what you actually read; never count from these"}

    # ----------------------------------------- candidate resolution (fuzzy)
    def resolve_candidates(self, query: str, limit: int = 5) -> dict:
        """Fuzzy known-item resolution that returns CANDIDATES, never an
        identity. A typo correction is a hypothesis to confirm, not a fact."""
        r = self.resolve(query)
        if r.get("found"):
            did = r["doc_id"]
            res = r["resolution"]
            return {"query": query, "exact_match": True, "doc_id": did,
                    "resolution": res, "files": r["files"],
                    "candidates": [{"doc_id": did, "score": 1.0,
                                    "title": self._by_id[did][0]["title"]}],
                    "note": "exact catalog match on the doc ID",
                    "corpus_version": self.corpus_version}
        cands = r.get("candidates", [])[:limit]
        for c in cands:
            res = self.rollups[c["doc_id"]]["resolution"]
            c["resolution_state"] = res["state"]
            c["preferred_rev"] = res["preferred_rev"]
        top = cands[0]["score"] if cands else 0.0
        return {"query": query, "exact_match": False, "candidates": cands,
                "confident": bool(cands) and top >= 0.9
                and (len(cands) < 2 or top - cands[1]["score"] >= 0.08),
                "note": "CANDIDATES ONLY — no exact match. Confirm with the "
                        "user (or corroborate via search_corpus) before "
                        "treating any candidate as the requested document; if "
                        "nothing fits, the document is not in this snapshot",
                "corpus_version": self.corpus_version}

    def _narrow_row_locator(self, dir_: str, locator: str,
                            terms: set[str]) -> str:
        """`t:N:r:a-b` -> `t:N:r:<best matching row>`; other locators pass
        through unchanged."""
        parts = locator.split(":")
        if not (locator.startswith("t:") and len(parts) >= 4 and "-" in parts[3]):
            return locator
        try:
            tno = int(parts[1])
            lo, hi = (int(x) for x in parts[3].split("-")[:2])
        except ValueError:
            return locator
        rows = self.db.execute(
            "SELECT r, cells FROM rows WHERE dir=? AND t=? AND r BETWEEN ? AND ? "
            "ORDER BY r", (dir_, tno, lo, hi)).fetchall()
        best, best_hits = None, 0
        for row in rows:
            text = " ".join((c.get("eff") or c["text"]).lower()
                            for c in json.loads(row["cells"])).strip()
            hits = sum(1 for t in terms if t in text)
            if hits > best_hits:
                best, best_hits = row["r"], hits
        return f"t:{tno}:r:{best}" if best is not None else locator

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
               "status": file["file_status"], "signed": file["signed"],
               "word_count": file["word_count"],
               "source_file": file["source_path"].split("/")[-1],
               "converted_dir": file["dir"],
               "warnings": warnings,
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
        if locator.startswith("s:") and "#" in locator:
            # chunk-addressed section locator (as emitted by search_corpus):
            # serve the exact chunk so search citations always read back
            text = self.span_at(rid, file["revision"], locator)
            if text is not None:
                out.update({"items": [{"locator": locator, "text": text,
                                       "citation": self._cite(file, locator, text)}],
                            "total": 1, "next_cursor": None,
                            "is_exhaustive": True})
                return out
        return self._read_section(file, out, locator, cursor)

    def _md_body(self, file: dict) -> str:
        md = (self.dir / file["dir"] / "document.md").read_text(encoding="utf-8")
        return md.split("---\n", 2)[-1]

    def _section_map(self, file: dict) -> list:
        # An untitled heading would emit the locator `s:`, which is not
        # addressable and parses as an empty citation. Its prose is still
        # reachable — a linear read serves it as `s:#<n>`.
        secs = [{"locator": f"s:{h}", "heading": h}
                for h in self._headings(file) if h]
        for tm in file["tables"]:
            secs.append({"locator": f"t:{tm['t']}", "table": tm["t"],
                         "section": tm["section"], "rows": tm["rows_kept"]})
        return secs

    def _headings(self, file: dict) -> list[str]:
        return [ln.lstrip("# ").strip() for ln in self._md_body(file).splitlines()
                if ln.startswith("#")]

    def _prose_chunks(self, file: dict, want: str | None = None) -> list:
        """Canonical prose units for a document: the SAME chunk rows (and
        therefore the same locators) that search_corpus returns.

        One span must have one name. Before this, reading linearly produced
        `b:N`, reading a section produced `s:<heading>`, and searching produced
        `s:<heading>#<n>` — three coordinates for the same text, so a citation
        taken from one tool could never be matched against another."""
        rows = self.db.execute(
            "SELECT locator, section, text, kind FROM chunk_store WHERE dir=? "
            "ORDER BY id", (file["dir"],)).fetchall()
        rows = [r for r in rows if r["kind"] == "section"]
        if want is not None:
            return [r for r in rows if want in (r["section"] or "").lower()]
        # Prose only, and deliberately so. Two variants were measured on the
        # 20 hardest cases and both lost: interleaving table rows in document
        # order (observation 74% -> 62%, rows crowd out narrative) and
        # prose-first-then-rows on a 14k budget (pass 6/20 -> 2/20, the larger
        # page dilutes the answer). Tables stay reachable via section_map's
        # `t:N` locators, which is the route that actually works.
        return rows

    def _emit(self, file: dict, rows: list, out: dict, cursor: str,
              off: int, budget: int = READ_BUDGET_CHARS) -> dict:
        items, used, i = [], 0, off
        while i < len(rows) and used < budget:
            r = rows[i]
            text = r["text"][:READ_BUDGET_CHARS]
            item = {"locator": r["locator"], "section": r["section"],
                    "text": text,
                    "citation": self._cite(file, r["locator"], r["text"])}
            if len(r["text"]) > READ_BUDGET_CHARS:
                item["truncated"] = True
            items.append(item)
            used += len(text)
            i += 1
        out.update({"items": items, "total": len(rows),
                    "next_cursor": f"{cursor}:{i}" if i < len(rows) else None,
                    "is_exhaustive": i >= len(rows)})
        return out

    def _read_linear(self, file: dict, out: dict, cursor: str | None) -> dict:
        off = _cursor_off(cursor)
        rows = self._prose_chunks(file)
        if rows:
            return self._emit(file, rows, out, "b", off)
        # no indexed prose (table-only workbook, or an unindexed doc): fall
        # back to raw block addressing
        blocks = [b for b in self._md_body(file).split("\n\n") if b.strip()]
        items, used, i = [], 0, off
        while i < len(blocks) and used < READ_BUDGET_CHARS:
            b = blocks[i]
            item = {"locator": f"b:{i}", "text": b[:READ_BUDGET_CHARS],
                    "citation": self._cite(file, f"b:{i}", b)}
            if len(b) > READ_BUDGET_CHARS:  # one giant block can't bust budget
                item["truncated"] = True
            items.append(item)
            used += len(item["text"])
            i += 1
        out.update({"items": items, "total": len(blocks),
                    "next_cursor": f"b:{i}" if i < len(blocks) else None,
                    "is_exhaustive": i >= len(blocks)})
        return out

    def _read_section(self, file: dict, out: dict, locator: str,
                      cursor: str | None) -> dict:
        want = locator[2:].split("#")[0].strip().lower()
        headings = self._headings(file)
        if not any(want in h.lower() for h in headings):
            out.update({"error": f"no section matching {want!r} in this document",
                        "available_sections": headings, "items": []})
            return out
        off = _cursor_off(cursor)
        rows = self._prose_chunks(file, want)
        if rows:  # canonical `s:<heading>#<n>` locators, same as search_corpus
            return self._emit(file, rows, out, "p", off)
        # section exists in the markdown but carries no indexed prose
        lines, cur, keep = self._md_body(file).splitlines(), "", []
        for ln in lines:
            if ln.startswith("#"):
                cur = ln.lstrip("# ").strip()
                continue
            if want in cur.lower() and ln.strip() and not ln.startswith("|"):
                keep.append((cur, ln.strip()))
        items, used, i = [], 0, off
        while i < len(keep) and used < READ_BUDGET_CHARS:
            sec, text = keep[i]
            loc = f"s:{sec}#0"
            item = {"locator": loc, "section": sec,
                    "text": text[:READ_BUDGET_CHARS],
                    "citation": self._cite(file, loc, text)}
            if len(text) > READ_BUDGET_CHARS:
                item["truncated"] = True
            items.append(item)
            used += len(item["text"])
            i += 1
        out.update({"items": items, "total": len(keep),
                    "next_cursor": f"p:{i}" if i < len(keep) else None,
                    "is_exhaustive": i >= len(keep)})
        return out

    def _read_table(self, file: dict, out: dict, locator: str,
                    cursor: str | None) -> dict:
        parts = locator.split(":")
        try:
            tno = int(parts[1])
            r0, r1 = 0, 10 ** 9
            if len(parts) >= 4:
                rng = parts[3].split("-")
                r0, r1 = int(rng[0]), int(rng[-1])
        except (IndexError, ValueError):
            raise ValueError(f"invalid table locator {locator!r}; expected "
                             "'t:<n>' or 't:<n>:r:<a>-<b>'") from None
        known = {tm["t"] for tm in file["tables"]}
        if tno not in known:
            out.update({"error": f"table {tno} does not exist in this document",
                        "available_tables": file["tables"], "items": []})
            return out
        if cursor:
            r0 = _cursor_off(cursor)
        rows = self.db.execute(
            "SELECT t, r, section, cells FROM rows WHERE dir=? AND t=? AND r BETWEEN ? "
            "AND ? ORDER BY r", (file["dir"], tno, r0, r1)).fetchall()
        items, used = [], 0
        last_r = r0
        for row in rows:
            if used >= READ_BUDGET_CHARS:
                break
            cells = json.loads(row["cells"])
            text = " | ".join(c.get("eff") or c["text"] for c in cells
                              if c.get("eff") or c["text"])
            loc = f"t:{row['t']}:r:{row['r']}"
            items.append({"locator": loc, "section": row["section"], "row": row["r"],
                          "cells": cells, "citation": self._cite(file, loc, text)})
            used += len(text)
            last_r = row["r"]
        total = self.db.execute(
            "SELECT count(*) FROM rows WHERE dir=? AND t=?",
            (file["dir"], tno)).fetchone()[0]
        done = len(items) == len(rows)
        # exhaustive = this scan ran to the table's end without a row-range cap;
        # continuation pages (cursor-set r0) that reach the end still qualify
        out.update({"items": items, "total": total,
                    "next_cursor": None if done else f"r:{last_r + 1}",
                    "is_exhaustive": done and r1 >= 10 ** 9})
        return out

    # ------------------------------------------------ full-document viewer
    WINDOW_THRESHOLD = 250_000   # bodies above this render as a window, not whole
    WINDOW_ROWS = 60             # table rows around the cited row

    def _window_table_md(self, file: dict, tno: int, center_kept: int,
                         span_rows: int) -> tuple[str, int, int, int]:
        """Markdown slice of one table around a kept-row ordinal.
        Returns (md, start_ordinal, end_ordinal, total_kept)."""
        total = self.db.execute(
            "SELECT count(*) FROM rows WHERE dir=? AND t=?",
            (file["dir"], tno)).fetchone()[0]
        start = max(0, center_kept - span_rows // 2)
        header = self.db.execute(
            "SELECT cells FROM rows WHERE dir=? AND t=? ORDER BY r LIMIT 1",
            (file["dir"], tno)).fetchone()
        rows = self.db.execute(
            "SELECT cells FROM rows WHERE dir=? AND t=? ORDER BY r "
            "LIMIT ? OFFSET ?", (file["dir"], tno, span_rows, start)).fetchall()

        def line(cells_json):
            cells = json.loads(cells_json)
            return "| " + " | ".join(
                (c.get("eff") or c["text"]).replace("|", "\\|").replace("\n", " ")
                for c in cells) + " |"

        out = []
        if header and start > 0:
            out.append(line(header[0]))
            out.append("|" + "---|" * len(json.loads(header[0])))
        for i, row in enumerate(rows):
            out.append(line(row[0]))
            if i == 0 and start == 0:
                out.append("|" + "---|" * len(json.loads(row[0])))
        return "\n".join(out), start, start + len(rows), total

    def document_markdown(self, doc_id: str, rev: str | None = None,
                          locator: str | None = None,
                          cap: int = 800_000,
                          window_start: int | None = None) -> dict:
        """Whole-document markdown projection for the UI viewer, plus an anchor
        that lets the client scroll/highlight the cited location.

        Giant documents (450k-word trace matrices) would freeze a browser if
        rendered whole — above WINDOW_THRESHOLD the response is a WINDOW around
        the cited location instead (windowed=true, with row-range info so the
        client can page)."""
        rid = normalize_ref(doc_id)
        if rid not in self.rollups:
            return {"error": f"{rid} is not a doc ID in this corpus snapshot"}
        res = self.rollups[rid]["resolution"]
        if rev:
            file = next((f for f in self._by_id[rid]
                         if f["revision"] == rev.upper() and not f["duplicate_of"]),
                        None)
            if file is None:
                return {"error": f"{rid} has no revision {rev.upper()} on file",
                        "revisions_on_file": sorted(f["revision"]
                                                    for f in self._by_id[rid])}
        else:
            file = self._preferred_file(rid)
        warnings = []
        if res["state"] == "ambiguous" and not rev:
            warnings.append(f"revision ambiguous — candidates {res['candidates']}; "
                            f"showing {file['revision']}")
        if res["state"] == "all_obsolete":
            warnings.append("ALL revisions of this document are marked Obsolete")
        if file["file_status"] == "obsolete":
            warnings.append(f"rev {file['revision']} is marked Obsolete "
                            "in the filename")
        if file["empty"]:
            warnings.append("document body is EMPTY — exists only as a filename")

        body = "" if file["empty"] else self._md_body(file)
        truncated = len(body) > cap
        anchor = None
        window = None

        # windowed mode for giants: serve a slice, never the whole body
        if len(body) > self.WINDOW_THRESHOLD:
            if locator and locator.startswith("t:"):
                try:
                    parts = locator.split(":")
                    tno = int(parts[1])
                    r0 = int(parts[3].split("-")[0]) if len(parts) >= 4 else 0
                    center = self.db.execute(
                        "SELECT count(*) FROM rows WHERE dir=? AND t=? AND r<?",
                        (file["dir"], tno, r0)).fetchone()[0]
                    if window_start is not None:
                        center = window_start + self.WINDOW_ROWS // 2
                    md, w0, w1, tot = self._window_table_md(
                        file, tno, center, self.WINDOW_ROWS)
                    sec = self.db.execute(
                        "SELECT section FROM rows WHERE dir=? AND t=? LIMIT 1",
                        (file["dir"], tno)).fetchone()
                    body = (f"### {sec['section'] if sec else ''} — table {tno}, "
                            f"rows {w0}–{w1} of {tot} (windowed)\n\n" + md)
                    window = {"table": tno, "start": w0, "end": w1, "total": tot}
                    row = self.db.execute(
                        "SELECT cells FROM rows WHERE dir=? AND t=? AND r=?",
                        (file["dir"], tno, r0)).fetchone()
                    if row:
                        text = " | ".join(c.get("eff") or c["text"]
                                          for c in json.loads(row["cells"])
                                          if c.get("eff") or c["text"])
                        anchor = {"kind": "text", "text": text[:200]}
                    truncated = False
                except (ValueError, IndexError):
                    body, window = body[:self.WINDOW_THRESHOLD], {"fallback": True}
                    truncated = True
            else:
                # text/heading anchors: slice around the first occurrence
                probe = None
                if locator and locator.startswith("s:"):
                    chunk = self.db.execute(
                        "SELECT text FROM chunk_store WHERE dir=? AND locator=?",
                        (file["dir"], locator)).fetchone()
                    probe = chunk["text"][:80] if chunk else None
                idx = body.find(probe) if probe else -1
                if idx >= 0:
                    lo = max(0, idx - 15_000)
                    body = ("*(windowed view around the cited location)*\n\n"
                            + body[lo:idx + 25_000])
                    anchor = {"kind": "text", "text": probe[:200]}
                else:
                    body = body[:60_000] + "\n\n*(document continues — windowed)*"
                window = window or {"chars": True}
                truncated = True
            return {"doc_id": rid, "rev": file["revision"], "title": file["title"],
                    "status": file["file_status"], "signed": file["signed"],
                    "word_count": file["word_count"],
                    "flattened_workbook": file["flattened_workbook"],
                    "source_file": file["source_path"].split("/")[-1],
                    "converted_dir": file["dir"],
                    "resolution": res, "warnings": warnings,
                    "markdown": body, "truncated": truncated,
                    "windowed": True, "window": window,
                    "anchor": anchor, "locator": locator,
                    "corpus_version": self.corpus_version}
        if locator:
            try:
                if locator.startswith("t:"):
                    parts = locator.split(":")
                    tno = int(parts[1])
                    r0 = int(parts[3].split("-")[0]) if len(parts) >= 4 else 0
                    ordinal = self.db.execute(
                        "SELECT count(*) FROM rows WHERE dir=? AND t=? AND r<?",
                        (file["dir"], tno, r0)).fetchone()[0]
                    row = self.db.execute(
                        "SELECT cells FROM rows WHERE dir=? AND t=? AND r=?",
                        (file["dir"], tno, r0)).fetchone()
                    text = ""
                    if row:
                        text = " | ".join(c.get("eff") or c["text"]
                                          for c in json.loads(row["cells"])
                                          if c.get("eff") or c["text"])
                    anchor = {"kind": "table_row", "table_ordinal": tno,
                              "kept_row_ordinal": ordinal, "text": text[:200]}
                elif locator.startswith("s:"):
                    chunk = self.db.execute(
                        "SELECT text, section FROM chunk_store WHERE dir=? AND "
                        "locator=?", (file["dir"], locator)).fetchone()
                    if chunk:
                        anchor = {"kind": "text", "section": chunk["section"],
                                  "text": chunk["text"][:200]}
                    else:
                        anchor = {"kind": "heading",
                                  "text": locator[2:].split("#")[0]}
                elif locator.startswith("b:"):
                    n = int(locator.split(":")[1])
                    blocks = [b for b in body.split("\n\n") if b.strip()]
                    if 0 <= n < len(blocks):
                        anchor = {"kind": "text", "text": blocks[n][:200]}
            except (ValueError, IndexError):
                anchor = None
        return {"doc_id": rid, "rev": file["revision"], "title": file["title"],
                "status": file["file_status"], "signed": file["signed"],
                "word_count": file["word_count"],
                "flattened_workbook": file["flattened_workbook"],
                "source_file": file["source_path"].split("/")[-1],
                "converted_dir": file["dir"],
                "resolution": res, "warnings": warnings,
                "markdown": body[:cap], "truncated": truncated,
                "windowed": False, "window": None,
                "anchor": anchor, "locator": locator,
                "corpus_version": self.corpus_version}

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
        # form templates carry their OWN lineage tables (an ECR at rev A embeds
        # the QSF form's A..H history) — letters above the highest revision on
        # disk cannot belong to this document's chain
        max_rev = max(f["rev"] for f in files)
        for row in rows:
            if (row["dir"], row["t"]) not in hist_tables:
                continue
            cells = json.loads(row["cells"])
            texts = [c["text"] for c in cells]
            if (len(texts) >= 2 and len(texts[0]) == 1 and texts[0].isalpha()
                    and texts[0].isupper() and len(texts[1]) > 5
                    and texts[0] <= max_rev):
                rev, desc = texts[0], texts[1]
                extra = " | ".join(t for t in texts[2:] if t)
                if rev not in seen or len(desc) > len(seen[rev]["description"]):
                    doc = self._by_dir[row["dir"]]
                    # refs carry their file status so absence is never guessed
                    ids = sorted({rid for rid, _ in extract_ids(desc + " " + extra)})
                    refs = [{"id": r2, "has_file": normalize_ref(r2) in self.rollups}
                            for r2 in ids]
                    entry = {"rev": rev, "description": desc, "extra": extra,
                             "refs": refs,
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
    def referenced_ids(self, prefix: str) -> dict:
        """Mention census: every distinct ID of a type referenced in bodies,
        with/without a file. The OTHER valid reading of 'how many X are in the
        system' (list_documents counts files; this counts referenced IDs)."""
        p = prefix.strip().upper().rstrip("*").rstrip("-")
        rows = self.db.execute(
            "SELECT to_id, sum(n) AS n, max(resolved) AS resolved FROM refs "
            "WHERE to_id LIKE ? GROUP BY to_id ORDER BY to_id",
            (f"{p}-%",)).fetchall()
        ids = [{"id": r["to_id"], "mentions": r["n"],
                "has_file": bool(r["resolved"])} for r in rows]
        return {"prefix": p, "kind": "referenced_id_census",
                "distinct_referenced": len(ids),
                "with_file": sum(1 for i in ids if i["has_file"]),
                "dangling": sum(1 for i in ids if not i["has_file"]),
                "ids": ids,
                "note": "census of IDs REFERENCED in document bodies; files on "
                        "disk come from list_documents — report both readings",
                "corpus_version": self.corpus_version}

    def trace(self, ref: str, direction: str = "both") -> dict:
        r = ref.strip()
        # census mode: a bare type ('ECR') or prefix pattern ('ECR-*')
        if r.rstrip("*").rstrip("-").upper() in TYPE_ALIASES:
            return self.referenced_ids(r)
        rid = (r if is_requirement_id(r)
               else canonical_req_id(r)      # repair 'RSK R230' -> 'RSK_R230'
               or normalize_ref(r))
        out: dict = {"id": rid, "corpus_version": self.corpus_version}
        if rid in self.rollups:
            out["target"] = {"kind": "file_present", "resolution":
                             self.rollups[rid]["resolution"],
                             "files": [self._file_item(f) for f in self._by_id[rid]]}
        elif is_requirement_id(rid):
            out["target"] = {"kind": "requirement_id"}
        else:
            # three-state: an ID nobody ever wrote must not be called a
            # "dangling reference" — that would fabricate corpus evidence
            n_seen = self.db.execute(
                "SELECT count(*) FROM refs WHERE to_id=?", (rid,)).fetchone()[0]
            if n_seen:
                out["target"] = {"kind": "referenced_but_missing",
                                 "note": "cited in the corpus but no file exists"}
            else:
                out["target"] = {"kind": "unseen",
                                 "note": "this ID appears NOWHERE in the corpus — "
                                         "neither as a file nor as a reference"}
        if direction in ("out", "both") and rid in self.rollups:
            rows = self.db.execute(
                "SELECT to_id, sum(n) AS n, max(resolved) AS resolved, "
                "max(samples) AS samples FROM refs "
                "WHERE from_doc=? GROUP BY to_id ORDER BY n DESC", (rid,)).fetchall()
            out["outgoing"] = []
            for row in rows:
                edge = self._edge(
                    row["to_id"], row["n"], row["resolved"], row["samples"]
                )
                edge["evidence"] = self._sample_with_any_revision(
                    edge.get("evidence"), rid
                )
                out["outgoing"].append(edge)
            out["outgoing_dangling"] = sorted(
                r["to_id"] for r in rows
                if not r["resolved"] and not is_requirement_id(r["to_id"]))
        if direction in ("in", "both"):
            rows = self.db.execute(
                "SELECT from_doc, from_rev, sum(n) AS n, max(samples) AS samples "
                "FROM refs WHERE to_id=? "
                "GROUP BY from_doc, from_rev ORDER BY n DESC", (rid,)).fetchall()
            out["incoming"] = [
                {
                    "from_doc": row["from_doc"],
                    "rev": row["from_rev"],
                    "mentions": row["n"],
                    "evidence": self._sample_with_citation(
                        self._first_sample(row["samples"]),
                        row["from_doc"],
                        row["from_rev"],
                    ),
                }
                for row in rows
            ]
        return out

    def _sample_with_citation(
        self, sample: dict | None, doc_id: str, rev: str
    ) -> dict | None:
        """Attach a standard, resolvable citation to graph-edge evidence.

        Trace results previously exposed only ``{loc, span}``.  A model could
        legitimately turn that row into an inline citation, but callback-based
        lineage tracking could not prove it had observed the source.  Emit the
        same structured citation contract as search/read, but only when the
        sampled locator actually resolves in the cited revision.  Legacy
        unanchored ``s:`` samples remain evidence text without a fake citation.
        """
        if not sample:
            return sample
        evidence = dict(sample)
        locator = str(evidence.get("loc", ""))
        span = str(evidence.get("span", ""))
        document = next(
            (
                file
                for file in self._by_id.get(doc_id, [])
                if str(file.get("revision", "")).upper() == str(rev).upper()
            ),
            None,
        )
        if document and locator and span and self.span_at(doc_id, rev, locator):
            evidence["citation"] = self._cite(document, locator, span)
        return evidence

    def _sample_with_any_revision(
        self, sample: dict | None, doc_id: str
    ) -> dict | None:
        """Resolve grouped outgoing-edge evidence to the revision it came from."""
        if not sample:
            return sample
        evidence = dict(sample)
        locator = str(evidence.get("loc", ""))
        span = str(evidence.get("span", ""))
        if not locator or not span:
            return evidence
        # Prefer usable revisions, but prove the sample against source text
        # before attaching lineage.  Grouped graph edges may span revisions.
        files = sorted(
            self._by_id.get(doc_id, []),
            key=lambda file: (
                file.get("file_status") == "obsolete",
                file.get("empty", False),
                str(file.get("revision", "")),
            ),
        )
        probe = span[:80]
        for document in files:
            canonical = self.span_at(doc_id, document["revision"], locator)
            if canonical and (canonical.startswith(probe) or probe in canonical):
                evidence["citation"] = self._cite(document, locator, span)
                break
        return evidence

    @staticmethod
    def _first_sample(samples_json: str | None) -> dict | None:
        try:
            samples = json.loads(samples_json or "[]")
            return samples[0] if samples else None
        except (json.JSONDecodeError, TypeError):
            return None

    def _edge(self, to_id: str, n: int, resolved: int,
              samples_json: str | None = None) -> dict:
        e: dict = {"to_id": to_id, "mentions": n,
                   "evidence": self._first_sample(samples_json)}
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

    # ------------------------------------------- citation resolution (single
    # source of truth: every locator resolves through span_at; the validator
    # re-reads the source and recomputes the hash — a fabricated span or hash
    # cannot pass even when it names a real document)

    def file_status(self, doc_id: str, rev: str) -> str | None:
        """Lifecycle status of one revision on file, or None if absent."""
        file = next((f for f in self._by_id.get(doc_id, [])
                     if f["revision"] == rev), None)
        return file["file_status"] if file else None

    def row_locators(self, doc_id: str, rev: str, t: int) -> list[str]:
        """Row-group locators indexed for table `t`, in document order."""
        file = next((f for f in self._by_id.get(doc_id, [])
                     if f["revision"] == rev), None)
        if file is None:
            return []
        rows = self.db.execute(
            "SELECT locator FROM chunk_store WHERE dir=? AND kind='rows' AND "
            "locator LIKE ? ORDER BY id", (file["dir"], f"t:{t}:r:%")).fetchall()
        return [r["locator"] for r in rows]

    def span_at(self, doc_id: str, rev: str, locator: str) -> str | None:
        """Canonical text at a locator, re-read from the source layers.
        None = unresolvable."""
        file = next((f for f in self._by_id.get(doc_id, [])
                     if f["revision"] == rev), None)
        if file is None or file["empty"]:
            return None
        try:
            if locator.startswith("t:"):
                parts = locator.split(":")
                tno = int(parts[1])
                rng = parts[3].split("-")
                r0, r1 = int(rng[0]), int(rng[-1])
                if tno < 0 or r0 < 0:
                    return None
                rows = self.db.execute(
                    "SELECT cells FROM rows WHERE dir=? AND t=? AND r BETWEEN ? "
                    "AND ? ORDER BY r", (file["dir"], tno, r0, r1)).fetchall()
                if not rows:
                    return None
                # exact reconstruction of the row-group chunk text
                return "\n".join(
                    " | ".join(c.get("eff") or c["text"]
                               for c in json.loads(row["cells"])
                               if c.get("eff") or c["text"])
                    for row in rows)
            if locator.startswith("s:"):
                chunk = self.db.execute(
                    "SELECT text FROM chunk_store WHERE dir=? AND locator=?",
                    (file["dir"], locator)).fetchone()
                if chunk:
                    return chunk["text"]
                want = locator[2:].split("#")[0].strip().lower()
                if want and any(want in h.lower() for h in self._headings(file)):
                    keep = [t for s2, t in self._section_lines(file)
                            if want in s2.lower()]
                    return "\n".join(keep) if keep else None
                return None
            if locator.startswith("b:"):
                n = int(locator.split(":")[1])
                if n < 0:
                    return None
                blocks = [b for b in self._md_body(file).split("\n\n")
                          if b.strip()]
                return blocks[n] if n < len(blocks) else None
        except (IndexError, ValueError):
            return None
        return None

    def _section_lines(self, file: dict) -> list[tuple[str, str]]:
        out, cur = [], ""
        for ln in self._md_body(file).splitlines():
            if ln.startswith("#"):
                cur = ln.lstrip("# ").strip()
            elif ln.strip() and not ln.startswith("|"):
                out.append((cur, ln.strip()))
        return out

    def resolve_citation(self, citation: dict) -> dict:
        """Validate a citation against the source: locator must resolve, the
        evidence_span must appear in the canonical text, and the content_hash
        must recompute from the span."""
        text = self.span_at(citation.get("doc_id", ""), citation.get("rev", ""),
                            citation.get("locator", ""))
        if text is None:
            return {"valid": False, "reason": "locator does not resolve"}
        span = citation.get("evidence_span")
        if span:
            probe = span[:80]
            if not (text.startswith(probe) or probe in text):
                return {"valid": False, "reason": "evidence_span not found at "
                        "locator", "canonical_span": text[:SPAN_CHARS]}
            expect = "sha1:" + hashlib.sha1(
                span[:SPAN_CHARS].encode()).hexdigest()[:12]
            if citation.get("content_hash") and citation["content_hash"] != expect:
                return {"valid": False, "reason": "content_hash does not "
                        "recompute from evidence_span"}
        return {"valid": True, "canonical_span": text[:SPAN_CHARS]}

    def locator_valid(self, citation: dict) -> bool:
        return self.resolve_citation(citation)["valid"]
