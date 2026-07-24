"""Agent-facing search tools — thin JSON wrappers over CorpusStore.

P0: list_documents, search_corpus, read_passages
P1: get_revision_history, trace_references
"""

from __future__ import annotations

import json
from functools import lru_cache

from langchain_core.tools import tool

from agent.corpus import CorpusStore


@lru_cache(maxsize=1)
def get_store() -> CorpusStore:
    store = CorpusStore()
    store.build()
    return store


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _safe(fn, **kwargs) -> str:
    """Tool-call boundary: malformed LLM-generated args (bad cursors/locators)
    must come back as structured errors, not exceptions that abort the run."""
    try:
        return _j(fn(**kwargs))
    except (ValueError, KeyError, IndexError, TypeError) as e:
        return _j({"error": f"invalid arguments: {e}",
                   "hint": "cursors/locators must be taken verbatim from a "
                           "previous tool result"})


@tool
def list_documents(doc_type: str | None = None, title_query: str | None = None,
                   status: str = "preferred", include_all: bool = False,
                   cursor: str | None = None) -> str:
    """EXHAUSTIVE catalog listing — the ONLY valid source for counts and enumeration.

    Returns four count semantics (physical_files, non_empty_revisions, logical_ids,
    preferred_ids) plus items and an excluded_by_default disclosure (empty docs,
    obsolete files, all-obsolete IDs). Default view is one entry per logical doc ID
    with its revision resolution (preferred rev + basis, or candidates if ambiguous).

    doc_type accepts type codes (VVPR, RSK, BOM...) or plain phrases ("bill of
    materials", "risk"). title_query fuzzy-matches titles and doc IDs (typo-tolerant).
    status: preferred | obsolete | any. Call with no filters for a corpus overview.
    """
    return _safe(get_store().list, doc_type=doc_type, title_query=title_query,
                 status=status, include_all=include_all, cursor=cursor)


@tool
def search_corpus(query: str, mode: str = "bm25", doc_type: str | None = None,
                  include_obsolete: bool = False, cursor: str | None = None) -> str:
    """Full-text passage search (BM25) over all searchable document content.

    mode: "bm25" for topical queries; "exact" for literal strings and IDs
    ('21 CFR 820.30', 'K241567', 'RSK_R230', 'SUMMARY OF ACTION ITEMS').
    Results are paginated — follow next_cursor until is_exhaustive:true when the
    question is about "all X". Every hit carries a citation with a row/section
    locator. NEVER derive counts from search results; use list_documents.
    Obsolete revisions are excluded unless include_obsolete=true.
    """
    return _safe(get_store().search, query=query, mode=mode, doc_type=doc_type,
                 include_obsolete=include_obsolete, cursor=cursor)


@tool
def read_passages(doc_id: str, rev: str | None = None, locator: str | None = None,
                  cursor: str | None = None) -> str:
    """Read document content with citations. Defaults to the preferred revision and
    warns when the revision is ambiguous (lists candidates + basis), obsolete-only,
    or the body is empty.

    Large documents return a section_map first — then pass a locator:
      "s:<heading>"      a section by (partial) heading
      "t:<n>"            table n, row-integral, paginated
      "t:<n>:r:<a>-<b>"  a row range
      cursor "b:0"       page linearly from the start
    Every item carries a citation record {doc_id, rev, locator, evidence_span}.
    """
    return _safe(get_store().read, doc_id=doc_id, rev=rev, locator=locator,
                 cursor=cursor)


@tool
def get_revision_history(doc_id: str) -> str:
    """Revision chain for a doc ID: files on disk (with obsolete/signed status),
    the 4-state resolution, and per-revision change descriptions recovered from
    DOCUMENT REVISION HISTORY tables — including revisions whose files no longer
    exist (revisions_only_in_history). Use for 'what changed between rev X and Y'.
    """
    return _safe(get_store().revision_history, doc_id=doc_id)


@tool
def trace_references(id: str, direction: str = "both") -> str:
    """Follow the reference graph from a doc ID or requirement ID (PRD/SRS/RSK_R/TM).

    Returns outgoing references (with per-target status: files + resolution, or
    DANGLING when the cited document has no file) and incoming citations (which
    documents mention this ID). Use for traceability chains and gap analysis.

    CENSUS MODE: pass a type prefix like "ECR-*" (or just "ECR") to get every
    distinct ID of that type referenced anywhere in document bodies, split into
    with_file vs dangling — the second valid reading of "how many X exist"
    (list_documents counts files on disk; the census counts referenced IDs).
    """
    return _safe(get_store().trace, ref=id, direction=direction)


CORE_TOOLS = [list_documents, search_corpus, read_passages,
              get_revision_history, trace_references]
