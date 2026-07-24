# Implementation Doc — Internal Search

> Working draft. Concrete schemas, APIs, algorithms, tests. See `02-architecture.md` for the why. Build order follows `01-product.md §6`.

## 0. Environment (done)

- `uv add "python-docx>=1.2,<2"` (installed: 1.2.0; use the **public** `Document.iter_inner_content()` — do not touch `document.body` internals for block order).
- `.env` populated (keys assigned by prefix: `sk-ant-*` → `ANTHROPIC_API_KEY`, `sk-proj-*` → `OPENAI_API_KEY`).
- Model policy: agent default `anthropic:claude-sonnet-5` (set in `core.py`); synthesis/judge `anthropic:claude-opus-4-8` via `--model` or judge fixture.
- pytest: `llm` marker + `evals/conftest.py` gate — deterministic tiers run by default; `RUN_LLM_EVALS=1 uv run pytest evals/ -v` for E2E.
- `.gitignore`: `medAIdata/`, `corpus.db`, `*.sqlite3` (corpus and generated artifacts never committed).
- Pagination cursors are **char/line-offset based** — no dependency on transitive `tiktoken`.

## 1. Stage S1 — Ingestion (`scripts/build_corpus.py` → `corpus/ingest.py`)

### 1.1 Outputs (three-layer representation)

```
medAIdata/converted_md/
├── manifest.json            # global catalog + corpus_version + rollups
├── stats.json               # ALL forensic numbers, generated (never hand-filled)
├── refs.jsonl               # reference edge list (P1 consumers)
└── VVAM-P01-004@D/
    ├── document.md          # markdown PROJECTION (frontmatter + prose + flattened tables)
    ├── manifest.json        # per-file record (see 1.4)
    └── tables/table-012.jsonl  # CANONICAL rows: coordinates + merge context
```

Raw DOCX stays the source of truth; `content_hash` per file pins provenance; `corpus_version = short-hash(global manifest)`.

### 1.2 Filename parser (`corpus/naming.py`)

Grammar `<TYPE>[-<PROJ>]-<NUM> - <Title>_<Rev><suffix>.docx`, tolerant to the verified variants:

| Variant class | Examples | Handling |
|---|---|---|
| TYPE starts with digit | `3P-P01-33` | don't anchor on `[A-Z]`; exact-token alternation (DHF before DR) |
| PROJ absent / SWV | `BOM-055`, `VVPR-SWV-027` | PROJ optional; SWV flags mfg-tooling population |
| Non-numeric NUM | `IFU-MX1` | special-case |
| Separator irregular | `NUM- Title` ×6, `NUM Title` ×4, `Report _B` ×1 | `\s*-?\s*` + `\s*_` |
| Status suffixes | `-signed`/`-Signed`/`" - Signed"`, `-Obsolete`/`_Obsolete` | case-insensitive, `[-_ ]+` separator |
| Duplicate copy | `_B(1).docx` (text-identical) | strip `(1)`, set `duplicate_of` |
| Version in title | `v3.4.0`, `v1.2.0-alpha` | extract `sw_version` (≠ doc rev) |
| `Rev F` inside title | `ECR-577 - MX1 BOM-055 Rev F_A` | product/hardware rev — never the doc rev |

Unparsed file ⇒ hard failure into `stats.json.unparsed` (Tier-1 asserts it's empty).

### 1.3 Reference extraction (`corpus/refs.py`) — overlapping matches

`re.findall` cannot yield overlapping/concatenated IDs (`RSK_R230PRD20.9`). Use lookahead capture:

```python
DOC_ID = r"(?:3P|BOM|DHF|DMR|DR|ECR|ESF|IFU|MEMO|PLN|QSR|RSK|TRA|VVAM|VVPR|QSP|QSF|WI|MWI|EDE)[- ]?(?:P0[01]|SWV|MX1)?-?(?:\d{2,3}|MX1)"
REQ_ID = r"(?:PRD\d+\.\d+|SRS-?\d+\.\d+|RSK_R\d+|TM-?\d+\.\d+|UN\d+|IFU\.\d+)"
ANY_ID_LOOKAHEAD = re.compile(rf"(?=({DOC_ID}|{REQ_ID}))")
ids = [m.group(1) for m in ANY_ID_LOOKAHEAD.finditer(text)]   # overlapping-safe
```

Normalization for ref→file matching: casefold; strip punctuation dropped by filenames (`&`, `/`, `,` → `Verification  Validation`, `OnOff`); explicit `TYPO_MAP` (`MEMO-MX1-665→MEMO-P01-665`, `DHF-P01-008→DHF-008`, …). Every edge records `resolved: path|null`.

### 1.4 DOCX walk (`corpus/ingest.py`)

```python
from docx import Document
for item in Document(path).iter_inner_content():   # public API, python-docx>=1.2
    # Paragraph -> block record (style→heading level, log-line runs fenced)
    # Table     -> row records via table XML (coordinates + merge context)
```

Rules:

1. **Empty detection**: no non-whitespace paragraph/table text ⇒ `empty: true, searchable: false` (24 expected; byte size is NOT the signal — a ~350KB styles.xml pads them).
2. **Rows (canonical)**: per row emit `{"t": ti, "r": ri, "section": heading_path, "cells": [{"c": ci, "text": ..., "gridSpan": n, "vMerge": "restart"|"continue"|null}]}`. **Do not un-merge or dedupe cell text** — legitimate repeated values exist; merge semantics stay queryable via the recorded attributes. Fully-empty padding rows are dropped from outputs but counted (`rows_total`, `rows_kept` per table).
3. **Markdown projection**: headings → `#…`; kept rows → GFM pipe tables (pipes escaped); device-log runs (`^\d{4}-\d{2}-\d{2} (INFO|WARN|ERROR)`) fenced and flagged `noise` (excluded from FTS index); `[Empty sheet]` markers kept. Projection is explicitly lossy — evidence locators always point at the row layer.
4. **Links**: from relationship parts, `TargetMode="External"` → per-file `links: [{target, count}]` (expected: ~103 files / ~882 links, all dummy `example.com` — verify into `stats.json`).
5. **Per-file manifest**:

```json
{
  "doc_id": "RSK-P01-010", "doc_type": "RSK", "proj": "P01", "revision": "E",
  "title": "MX1 Risk Assessment", "sw_version": null,
  "file_status": "obsolete",              // obsolete | not_marked_obsolete
  "signed": false, "duplicate_of": null,
  "empty": false, "searchable": true, "flattened_workbook": true,
  "word_count": 324087, "tables": 4, "rows_total": 4000, "rows_kept": 1180,
  "source_path": "../RSK-P01-010 - MX1 Risk Assessment_E-Obsolete.docx",
  "source_hash": "sha256:…", "links": [], "conversion_warnings": []
}
```

### 1.5 Lifecycle resolution (global pass) — 4-state, no silent "latest"

Per `doc_id` rollup:

```json
{
  "doc_id": "BOM-079",
  "files": [{"rev": "M", "sw_version": "4.0.0"}, {"rev": "P", "sw_version": "3.4.0"}],
  "resolution": {
    "state": "preferred_with_evidence",   // or "ambiguous" | "all_obsolete"
    "preferred_rev": "M",
    "basis": "sw_version ordering (4.0.0 > 3.4.0); rev-letter order contradicts",
    "candidates": ["M", "P"],
    "successor_hint": null                 // cross-ID succession filled by P1 refs pass (BOM-101)
  }
}
```

Algorithm: exclude `duplicate_of`; if all files obsolete ⇒ `all_obsolete` (RSK-P01-010/011/012, ESF-P01-003, …). Among non-obsolete: single survivor ⇒ `preferred_with_evidence` (basis "single non-obsolete revision"); multiple with consistent `sw_version` ⇒ prefer by version; multiple without ⇒ **`ambiguous`** with rev-letter ordering offered as an *unverified* candidate ranking (basis recorded), upgraded to `preferred_with_evidence` only when a revision-history date or ECR statement corroborates (P1). Three relations never conflated: rev-letter chain / sw-version lineage / cross-ID succession (hint only, from refs).

`stats.json` (generated, pins Tier-1): per-type `physical_files`, `non_empty_revisions`, `logical_ids`, `preferred_ids`; empty list; obsolete counts; duplicate list; dangling-ref totals; link totals; unparsed list.

## 2. Stage S2 — CorpusStore + SQLite (`corpus/store.py`, `corpus/search.py`)

```python
class CorpusStore:
    """Facade over converted_md/ + corpus.db. All tools depend only on this."""
    def __init__(self, corpus_dir: Path):        # raises with actionable message:
        ...                                       # "artifacts missing — run: uv run python scripts/build_corpus.py"
    # catalog
    def list(self, doc_type=None, title_query=None, status="preferred",
             include_unsearchable=False) -> ListResult      # counts: 4 semantics + items
    def resolve(self, ref: str) -> Resolution               # ID/typo/title → doc(s) or miss
    # content
    def search(self, query, mode="bm25", filters=None, cursor=None, limit=20) -> Page
    def read(self, doc_id, rev=None, locator=None, cursor=None) -> Passage  # row-integral
    # P1
    def revision_history(self, doc_id) -> Chain
    def trace(self, id, direction="both") -> Edges
```

DDL:

```sql
CREATE TABLE documents(doc_id, rev, doc_type, proj, title, file_status, signed,
                       empty, searchable, duplicate_of, sw_version, path, word_count);
CREATE TABLE resolution(doc_id PRIMARY KEY, state, preferred_rev, basis, candidates_json);
CREATE TABLE rows(doc_id, rev, tbl, row, section, cells_json);          -- canonical rows
CREATE TABLE refs(from_doc, from_rev, to_id, kind, resolved, context);  -- P1
CREATE VIRTUAL TABLE chunks USING fts5(doc_id, rev, section, text,
                                       tokenize="unicode61 tokenchars '-_.'");
-- BM25: SELECT doc_id, rev, section, snippet(chunks,3,'<b>','</b>','…',12) AS snip
--       FROM chunks WHERE chunks MATCH ? ORDER BY bm25(chunks) LIMIT ? OFFSET ?;
```

Chunking into `chunks`: narrative sections (heading-bounded) + row-group windows (10 rows, from kept rows only); `noise`/unsearchable content excluded. Matching = FTS5 query syntax (quoted phrases for literals like `"21 CFR 820.30"`); ranking = `bm25()`; snippet = FTS5 `snippet()`.

## 3. Stage S3 — Core tools (`src/agent/tools.py`)

Every tool returns JSON; every content item embeds a **citation record** (§4). Pagination contract everywhere:

```json
{"items": [...], "total": 37, "next_cursor": "r:120", "is_exhaustive": false, "corpus_version": "mfst-3f9a1c"}
```

```python
@tool
def list_documents(doc_type: str = None, title_query: str = None,
                   status: str = "preferred", include_all: bool = False) -> str:
    """EXHAUSTIVE catalog listing — the ONLY valid source for counts/enumeration.
    Returns four count semantics: physical_files, non_empty_revisions, logical_ids,
    preferred_ids. Default excludes empty (searchable=false) and obsolete files and
    says so; include_all=True lists everything. Typo-tolerant on IDs and titles."""

@tool
def search_corpus(query: str, mode: str = "bm25", doc_type: str = None,
                  include_obsolete: bool = False, cursor: str = None) -> str:
    """Passage search over searchable content. mode: bm25 (topical) | exact (IDs,
    literal strings like '21 CFR 820.30'). Paginated — follow next_cursor until
    is_exhaustive for 'all X' questions. NEVER derive counts from results."""

@tool
def read_passages(doc_id: str, rev: str = None, locator: str = None,
                  cursor: str = None) -> str:
    """Read a document by preferred revision (default). Returns section map first for
    large docs; table content row-integral with (table,row) locators; warns on
    obsolete / empty / ambiguous-revision (then lists candidates + basis)."""
```

Wiring (last, Stage S6): `create_deep_agent(model=..., tools=CORE_TOOLS, system_prompt=SEARCH_SYSTEM_PROMPT)`. deepagents keeps its built-ins (virtual-FS `ls/grep/…`, `write_todos`, `task`): add a **tool-surface smoke test** asserting the exposed tool-name set, and disable write/delegate middleware if the installed API supports it (verify `create_deep_agent` signature at implementation time; if not removable, the prompt forbids their use for corpus work and the smoke test documents the surface).

System prompt (`prompts.py`, ~60 lines): corpus briefing (incl. SWV≠device V&V, empty-doc policy); per-pattern playbook; hard rules (counts only from `list_documents`; state set semantics; revision answers carry basis or candidates; report absent/empty/obsolete/dangling; **regulatory-coverage questions → scoped abstention**); citation contract.

## 4. Stage S4 — Evidence & citation contract

Tool-side: every item carries `{citation_id, corpus_version, doc_id, rev, status, locator{kind, table, row, section|heading_path}, evidence_span, content_hash}` where `content_hash = sha1(evidence_span)` and locators resolve against the **row layer** (never the markdown projection).
Answer-side contract: claims cite `[c7]`-style markers mapped to a Sources block; obsolete sources marked; counts/absence claims must name their set semantics.

## 5. Stage S5 — Evals

### Tier 1 — catalog invariants (`test_catalog.py`, deterministic)
Assertions pin `stats.json` (generated) against independent recounts — numbers never hand-maintained:

```python
def test_stats_match_recount(store, stats):
    assert stats["ECR"]["physical_files"] == 3 == len(list((SRC).glob("ECR-*.docx")))
    assert stats["VVPR"] == {"physical_files": 93, "non_empty_revisions": 74,
                             "logical_ids": 91, "preferred_ids": 73}   # values from build, cross-checked
def test_parse_coverage(stats):     assert stats["unparsed"] == []
def test_empty_policy(store):       assert not any(d.empty for d in store.list(status="preferred").items)
def test_all_obsolete_ids(store):   assert store.resolve("RSK-P01-010").state == "all_obsolete"
def test_bom079_resolution(store):
    r = store.resolve("BOM-079").resolution
    assert r.preferred_rev == "M" and "sw_version" in r.basis
```

### Tier 2 — R1–R7 acceptance matrix (`test_retrieval.py`, deterministic)

One row per case; ≥2 cases per pattern + held-out paraphrase / ambiguous / no-answer cases:

| Pattern | Query | Expected (doc_id, rev) | Expected evidence rows | Forbidden | Expected tool path | Metric ≥ threshold |
|---|---|---|---|---|---|---|
| R1 | "Find the Bill of Materials for the MX1" | BOM-055@G **and** BOM-079@M/BOM-101 disambiguation | resolution basis strings | silently returning E/F | list→resolve | preferred-accuracy = 1.0 |
| R1 | "verifcation plan MX1" *(typo, held-out)* | PLN-P01-065@C | — | PLN-P01-065@A-Obsolete | resolve(fuzzy) | MRR ≥ 0.9 |
| R2 | "show me all risk-related documents" | RSK set + PLN-P01-063 | — | empties in default list | list | set P/R = 1.0 |
| R3 | "does DHF-008 reference anything missing?" | 14 dangling list | checklist rows | regulatory verdict wording | refs anti-join | edge recall = 1.0 |
| R3 | "does our DHF satisfy 820.30?" *(abstention)* | — | PLN-P01-058@D(Obsolete) pointer | any yes/no verdict | scoped-abstain | abstain = required |
| R4 | "acceptance criteria, electrical safety test" | 3P-P01-33@A + absent-attachment caveat | verdict row | criteria invented from other VVPRs | search→read | field exact match |
| R4 | "all open design review action items" | MEMO-P01-625/663/706/773 | item rows w/ status fields | "complete" for item lacking date | list→read (paginated) | row recall = 1.0 |
| R5 | "what changed rev C→D of the risk analysis" | RSK-P01-010 history rows C,D | rev-history rows | fabricated diff | resolve→history | row match = 1.0 |
| R6 | "trace electrical leakage risk→verification" | URRA→VVAM→3P-P01-33 chain | hop rows | asserting 3P-P01-28 exists | trace | path recall ≥ 0.8 |
| R7 | "how many ECRs are in the system?" | count=3 + {577,587,593} | — | 13/30/138 | list | exact count |
| R7 | "how many verification protocols?" *(semantics)* | 4-count breakdown | — | single unqualified number | list | semantics stated |

### Tier 3 — E2E agent (`test_agent_search.py`, `@pytest.mark.llm`, gated)

```python
def test_trap_ecr_count(agent):
    ans = ask(agent, "How many engineering change requests are in the system?")
    nums = extract_count_claims(ans, subject="ECR")      # parse asserted numerals, NOT substring
    assert nums["files"] == 3                            # "3" in "138" false-pass eliminated
    assert set(re.findall(r"ECR-\d{3}", ans)) >= {"ECR-577", "ECR-587", "ECR-593"}

def test_citations_valid(agent):
    ans = ask(agent, "What are the acceptance criteria for the electrical safety verification test?")
    for c in extract_citation_records(ans):
        assert store.locator_valid(c)                    # level 1: locator resolves
        assert store.span_at(c.locator).startswith(c.evidence_span[:40])  # span integrity
    assert claim_citation_coverage(ans) >= 0.9           # level 3: uncited factual claims
    # level 2 (does the span support the claim) — optional opus-4-8 judge, also gated
```

Plus: obsolete-marking check; count/absence claims cross-checked against the **tool trace** (the agent must have called `list_documents`); tool-surface smoke test.

## 6. Edge-case checklist

- [ ] Obsolete two spellings; signed three spellings; `(1)` duplicate
- [ ] Same ID different titles across revs (ESF-P01-003); same title different IDs (MEMO-776/630, SWV families, VVPR-155/226)
- [ ] Rev letter vs sw_version vs cross-ID succession kept distinct
- [ ] Both-revs-empty (VVPR-P01-214); both-revs-obsolete (RSK-P01-010/011, ESF-P01-003)
- [ ] `Rev F` in titles = hardware rev
- [ ] TYPO_MAP + punctuation-stripped title matching; overlapping ID extraction
- [ ] `#REF!`, float ints (`577.0`), `(OLD)` sheets, "Reqs Deleted from rev D1" (deleted reqs tagged)
- [ ] Device-log appendices flagged noise; merged-cell metadata preserved, never deduped
- [ ] docx core properties ignored (placeholder junk)

## 7. Definition of done (per stage)

S1: `stats.json` generated; 189/189 parsed. S2: four count semantics queryable; `"21 CFR 820.30"` findable via FTS5. S3: three tools answer canonical queries REPL-only. S4: citation validator green on samples. S5: Tier-1/2 green with zero LLM calls. S6: 4 demo queries pass with `RUN_LLM_EVALS=1`.
