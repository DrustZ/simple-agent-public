# DESIGN — Internal Search over the MedAI QMS Corpus

**Thesis: every definitive claim is backed by a deterministic contract — set
semantics for counts, evidence spans for citations, explicit uncertainty for
revisions, and scoped abstention for compliance.**

Full working docs: [`docs/design/01-product.md`](docs/design/01-product.md)
(requirements, plan, costs), [`02-architecture.md`](docs/design/02-architecture.md)
(ADRs, tradeoffs), [`03-implementation.md`](docs/design/03-implementation.md)
(schemas, APIs, eval matrix), [`qa.md`](docs/design/qa.md) (decision trees:
why each choice, why not the alternatives), [`eval.md`](docs/design/eval.md)
(full evaluation design: metrics, cost/model-choice methodology,
sensitive-data strategy), [`extension.md`](docs/design/extension.md)
(cloud/product scale: 100M docs, working-set pattern, 100k queries/day).
This file is the summary.

## 1. What the corpus forensics showed (and why naive RAG loses here)

Before choosing infrastructure I profiled all 189 files. The findings drove
every decision — all statistics are **generated** into
`medAIdata/converted_md/stats.json` at build time and pinned by Tier-1 evals:

- **The filename is the metadata.** Doc ID, revision letter, `-signed`,
  `-Obsolete` exist *only* in filenames, never in body text. A body-text index
  (vector or keyword) cannot tell current from obsolete (30 obsolete files;
  several IDs have *no* active revision at all).
- **24 files (12.7%) are empty shells** — unembeddable, invisible to content
  search, yet they must appear in enumerations. The brief says to ignore them:
  the catalog keeps them with `searchable=false`, defaults exclude them, and
  every answer disclosing counts says so.
- **35 files are Excel workbooks flattened to Word**, sheets padded to exactly
  1000 rows (>90% empty cells), heavy merged cells; the trace matrix is 450k
  words. Fixed-size chunking floods any index with `| | |` fragments and
  shreds acceptance-criteria rows.
- **Counts are ambiguous by nature**: VVPR = 93 physical files, 74 non-empty
  revisions, 91 logical IDs, 73 non-empty logical IDs, 72 preferred IDs — five
  defensible answers to "how many protocols". 3 ECR files exist while ~138 ECR
  numbers are cited in bodies. Any single unqualified number is wrong.
- **Rev letters don't track recency** (BOM-079 rev P is *older* software than
  rev M; the true successor is a different ID, BOM-101), and the traceability
  graph lives in exact IDs inside table cells (`RSK_R230`, `PRD20.9`) across
  documents that share no vocabulary.
- **The example queries are boobytrapped**: there is no 510(k) summary file;
  Rev C and D of the risk analysis don't exist as files (their change log
  survives in rev E's revision-history table); `21 CFR 820.30` appears in
  exactly one document — an obsolete one.

## 2. Architecture

```
DOCX (source of truth)
  └─ ingest (deterministic, idempotent, ~40s) ────────────────────────────┐
       converted_md/<DOCID>@<REV>/ document.md   ← lossy grep/LLM view    │
                                   tables/*.jsonl ← canonical rows:       │
                                     (table,row,col) + gridSpan/vMerge    │
       manifest.json (catalog + 4-state revision resolution)              │
       refs.jsonl (reference edges, overlapping-match)   stats.json       │
  └─ corpus.db: documents/resolution/rows/refs + FTS5 BM25 chunks         │
                                                                          │
CorpusStore (single facade; all contracts live here) ─────────────────────┘
  └─ 5 tools → create_deep_agent(tools=..., system_prompt=playbook)
       list_documents   EXHAUSTIVE catalog: 4 count semantics + exclusions
       search_corpus    BM25/exact passages, paginated, never a count source
       read_passages    preferred-rev reads, row-integral tables, locators
       get_revision_history   chains incl. revisions that exist only in
                              history tables ("what changed C→D")
       trace_references  graph walk, dangling refs surfaced, both directions
```

Key decisions (full ADRs in `02-architecture.md`):

| Decision | Why | Rejected |
|---|---|---|
| Catalog-first (SQLite, stdlib) | 4 of 7 query patterns are set operations (count, anti-join, status filter) — similarity search cannot compute them | vector DB as backbone (status-blind, can't enumerate, empty docs unembeddable) |
| Agentic lexical retrieval + FTS5 BM25 | pivot signals are literal tokens (`820.30` occurs once; IDs carry the graph); hops cross vocabulary-disjoint docs | one-shot RAG (can't multi-hop, truncates enumerations) |
| Three-layer representation | markdown can't losslessly hold merged tables; evidence locators must point at rows, not prose | "convert to md, done" |
| 4-state revision resolution | `not_marked_obsolete` ≠ current; ambiguity returned with candidates + basis | "highest rev letter wins" (provably wrong twice) |
| Scoped abstention on compliance | reference anti-join proves *snapshot completeness*, not regulatory sufficiency; no authoritative clause set exists in-corpus | LLM-memory compliance verdicts |
| Dense embeddings deferred to roadmap | at 189 docs, alias table + BM25 covers vocabulary gaps; embeddings add nothing the traps need | — (P2 with RRF fusion at scale) |

## 3. Citations

Every tool item carries `{citation_id, corpus_version, doc_id, rev, status,
locator, evidence_span, content_hash}` where locators resolve against the row
layer (`t:12:r:4`) — a citation is machine-checkable, not decorative. The agent
contract requires `[DOC-ID Rev X, locator]` on every claim, `(Obsolete)`
markers, and named set semantics on every count.

## 4. Evals (`evals/`, 80 tests)

| Tier | What | Cost |
|---|---|---|
| 1 — catalog invariants (11) | generated stats vs independent recounts: 189/189 parsed, ECR=3, VVPR 93 files / 74 non-empty / 91 IDs / 73 non-empty IDs / 72 preferred, 24 empty, all-obsolete IDs, BOM-079 sw-version resolution, BOM-055 ambiguity | free, always run |
| 2 — acceptance matrix + regressions (44) | per query pattern: expected docs/rows (exact-set, not subset), forbidden results, exhaustiveness, typo + held-out cases, citation span/hash re-verification against the source, plus regressions from two adversarial audits (LIKE-wildcard escaping, typo-edge normalization, duplicate de-indexing, vMerge effective-text, edge provenance, three-state absence, 16-thread concurrency, windowed reads, obsolete-filter disclosure) | free, always run |
| 3 — brief-query mapping (14) | every example query in the brief (B1–B14) mapped 1:1 to a deterministic test | free, always run |
| 4 — E2E agent (11) | parsed count claims (no `"3" in "138"` false passes), absence honesty, ghost-revision recovery, citation resolution, scoped abstention, action-item synthesis, 3P mapping, completed-vs-planned decomposition | `RUN_LLM_EVALS=1` |

Run: `uv run pytest evals/` (deterministic tiers) ·
`RUN_LLM_EVALS=1 uv run pytest evals/` (all) ·
`uv run python scripts/demo.py` (walkthrough queries).

## 5. What I'd do with more time

Hybrid dense+BM25 (RRF) for vocabulary bridging at scale; cross-encoder rerank;
promote refs to a first-class store with typo-cluster resolution; regulatory
clause sets as controlled inputs to turn the abstention into a deterministic
coverage join; connector sync + ACL filtering at the tool layer; gold set mined
from production conversations; frontend source rendering.
