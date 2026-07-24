# Architecture Doc — Internal Search

> Working draft. Problem/requirements in `01-product.md`; concrete APIs, schemas and tests in `03-implementation.md`; defense Q&A in `qa.md`.

**Central thesis:** *Every definitive claim is backed by a deterministic contract — set semantics for counts, evidence spans for citations, explicit uncertainty for revisions, and scoped abstention for compliance.*

## 1. Design principles (derived from corpus forensics, not theory)

1. **The filename is the metadata.** Doc ID, revision, obsolete/signed status exist *only* in filenames. Any design that indexes body text alone is blind to document lifecycle.
2. **Table cells are the relations.** Traceability (risk → requirement → verification) is carried by exact IDs (`RSK_R230`, `PRD20.9`, `VVPR-P01-081`) inside flattened-spreadsheet cells. Following them is graph traversal, not similarity search.
3. **Absence is an answer — and it must be versioned.** Hundreds of cited doc IDs have no file; 24 files are empty; several IDs exist only in obsolete form. "Not in the corpus" claims are made against a pinned `corpus_version` over a closed-world catalog.
4. **Determinism where possible, LLM where necessary.** Parsing, counting, joining, citation validation are code. Query understanding, multi-hop planning, synthesis are the agent.
5. **Uncertainty is a first-class output.** When revision lineage can't be uniquely resolved, return candidates + reasons — never silently manufacture a "latest". When a judgment needs an authority we don't have (regulatory clause sets), abstain with scope stated.
6. **Agentic lexical search over embedding infra at this scale.** 189 documents; the discriminative signals are literal tokens. Embeddings are a P2 enhancement (vocabulary bridging), not the backbone.

## 2. Document representation — three layers (ADR-1)

**Decision:** three coordinated representations, built once by a deterministic, idempotent pipeline:

| Layer | Form | Role |
|---|---|---|
| Raw DOCX | `medAIdata/*.docx` | **Source of truth.** Never modified; content hashes pin provenance |
| Structured blocks/rows | per-doc `tables/table-NNN.jsonl` + block records | **Canonical search representation.** Every table row keeps `(table, row, col)` coordinates, `gridSpan`/`vMerge` merge context, section path. Row-level evidence locators live here |
| Markdown projection | per-doc `document.md` + YAML frontmatter | **Human/LLM/grep-readable view.** Lossy by design (merged cells flattened, padding stripped) — never used as evidence ground truth |

**Why not "convert to markdown, done":** markdown cannot represent `vMerge`/`gridSpan` losslessly (35 flattened workbooks are full of them), and naive "un-merge dedup" risks deleting legitimate repeated values. Verified: 0 images, but **103 files carry 882 external hyperlinks** (all dummy `example.com` signature links) — recorded in manifests, no media pipeline needed. Padding (sheets padded to exactly 1000 rows) is stripped from the projection **with counts recorded** (`rows_total`/`rows_kept`), so nothing disappears silently.

**Empty-doc policy** (brief: *"Ignore all empty docs"*): the catalog **keeps** all 24 empty files with `searchable=false`; every default search/count/enumeration **excludes** them and discloses the exclusion; they remain visible to provenance/gap reporting (e.g., a traceability hop landing on an empty file is reported as such, not silently dropped).

## 3. High-level architecture

```
┌────────────────────────────────────────────────────────────────┐
│ L3  ORCHESTRATION — deepagents (LangGraph) + system prompt      │
│     playbook routing · multi-hop traversal · citation contract  │
│     honest degradation: absent / empty / obsolete / ambiguous   │
├────────────────────────────────────────────────────────────────┤
│ L2  TOOLS (create_deep_agent(tools=[...]))                      │
│     P0: list_documents · search_corpus · read_passages          │
│     P1: get_revision_history · trace_references                 │
├────────────────────────────────────────────────────────────────┤
│ L1  STORAGE — CorpusStore over:                                 │
│     converted_md/ (projections + manifests + row JSONL)         │
│     corpus.db: documents · rows · chunks(FTS5/BM25) · refs      │
│     corpus_version = hash(manifest)                             │
├────────────────────────────────────────────────────────────────┤
│ L0  INGESTION (offline, deterministic, idempotent, ~seconds)    │
│     tolerant filename parser → structural extraction (blocks,   │
│     rows+merge context) → reference extraction (overlapping-    │
│     match) → lifecycle resolution (4-state) → stats.json        │
└────────────────────────────────────────────────────────────────┘
```

Single choke point: `src/agent/core.py::make_agent()` — tools + system prompt registered once, inherited by CLI, FastAPI server, and evals.

## 4. Key decisions & tradeoffs (ADR style)

### ADR-2: Catalog-first (SQLite) rather than retrieval-first
Catalog answers 4 of 7 patterns *primarily* (known-item, exploratory, enumeration, revision). Counts and coverage analyses are set operations (`COUNT`, anti-join) with **explicit set semantics** — four defined counts: `physical_files`, `non_empty_revisions`, `logical_ids`, `preferred_ids`. No similarity search computes an anti-join.
*Tradeoff:* upfront tolerant parsing of an irregular grammar; mitigated by table-driven edge-case tests + full-coverage assert.

### ADR-3: Layered retrieval stack — FTS5/BM25 is **P0**, dense is P2
| Query need | Mechanism |
|---|---|
| Exact ID / exact title | catalog lookup (normalized) |
| Fuzzy title / type alias ("bill of materials" → BOM) | catalog + alias table + normalized fuzzy match |
| Topical passage search ("battery charging safety") | **SQLite FTS5 BM25** over structure-aware chunks, `tokenchars '-_'` so IDs stay atomic |
| Traceability | reference-graph exact traversal (P1) |
| Vocabulary bridging | dense embeddings + RRF fusion (P2 roadmap) |

Every search response carries the pagination/exhaustiveness contract: `{items, total, next_cursor, is_exhaustive, corpus_version}` — "all open action items" style queries page through the full qualifying set instead of silently truncating at `max_results`.
*Rejected as backbone:* vector-only RAG — status-blind (lifecycle lives in filenames), can't enumerate, 24 empty docs unembeddable, padded-table chunk pollution, hallucinated counts.

### ADR-4: Revision lifecycle — 4-state status, three distinct relations, no silent "latest"
File-level: `obsolete` | `not_marked_obsolete` (absence of a marker is **not** proof of currency). Doc-level resolution: `preferred_with_evidence` (basis recorded: revision-history dates, ECR statements, sw-version ordering, or single-survivor) | `ambiguous` (candidates + reasons returned).
Three relations kept separate — same-ID rev-letter chain; title-embedded **software version** lineage (BOM-079 `_P`=v3.4.0 is *older* than `_M`=v4.0.0); cross-ID succession (BOM-079 → BOM-101, evidence: ECR-587). Conflating them is how "highest letter wins" picks wrong twice.
Known-item consequence: *"find the BOM"* is itself ambiguous (BOM-055 top-level assembly vs BOM-079/101 software BOMs) — the answer disambiguates first, then states its revision basis or candidates.

### ADR-5: Compliance questions are **scoped** — snapshot completeness ≠ regulatory coverage
The reference anti-join answers exactly one construct: *do the documents referenced by an anchor doc (e.g., DHF-008's checklist) exist in the current corpus snapshot?* → resolved / dangling / obsolete-only, deterministically.
It does **not** answer *"does our DHF satisfy 21 CFR 820.30?"* — that requires an authoritative clause set we don't have (the literal `820.30` appears in exactly one, obsolete, document). Without a controlled clause list the system **abstains from the regulatory judgment** and offers: (a) the snapshot-completeness report, (b) the docs citing the regulation, with statuses. If the customer supplies a clause set, coverage becomes another deterministic join.
*Why this matters:* an RA professional is the largest persona; a fabricated compliance verdict is an audit finding.

### ADR-6: Agentic multi-step (find/grep/read) over one-shot RAG
Three patterns are inherently multi-hop: the chain URRA row → `RSK_R230` → VVAM row → 3P-P01-33 is carried by exact IDs across documents that share almost no vocabulary — no embedding crosses that hop. At 189 docs, per-hop latency is trivial and the tool trace doubles as an audit log.
*Tradeoff:* 5–15 LLM round-trips on hard queries; accepted per NFR, mitigated by catalog fast-paths for cheap patterns.

### ADR-7: LLM-routed strategy, not a hardcoded query classifier
Tool descriptions + hard rules ("counts only from `list_documents`") + deepagents' planning loop; misroutes visible in traces, caught by acceptance-matrix evals. Note: deepagents' built-in `ls/grep/read_file` operate on a **virtual filesystem** and can't see the corpus; our tools are the only corpus path. As built, the built-ins remain enabled and a smoke test pins our `CORE_TOOLS` set (not the compiled agent's full surface — known limitation); excluding write/delegate built-ins via deepagents **Profiles** plus a compiled-surface assertion is planned hardening.

### ADR-8: Structure-aware chunking, two regimes
Narrative docs → heading-bounded section chunks; flattened workbooks → sheet/row-group chunks from the **row layer** (padding excluded, rows integral); VVPR device-log appendices excluded from the index (still readable on demand). Fixed-size chunking is rejected: it shreds acceptance-criteria rows and floods the index with `| | |` fragments.

## 5. Query pattern → strategy routing

| Pattern | Primary | Secondary | Contract obligations |
|---|---|---|---|
| Known-item | catalog exact/fuzzy → disambiguate → preferred rev **with basis** | FTS5 title/alias | candidates+reasons when ambiguous; miss ⇒ body search ⇒ versioned "not in corpus" |
| Exploratory | catalog filter (+aliases) | FTS5 topical | four-count header; obsolete/empty excluded by default & disclosed |
| Compliance cross-ref | anchor-doc refs → anti-join (snapshot completeness) | FTS5 for clause literals | **abstain** from regulatory verdicts absent a clause set |
| Extraction & synthesis | catalog locate → `read_passages` (row-integral) | FTS5 section anchors | row/field citations; paginate the full qualifying set |
| Revision tracking | catalog chain + rev-history rows (P1) | ECR bodies | 4-state status; nonexistent revs stated |
| Cross-doc analysis | `trace_references` graph walk (P1) | FTS5 for ID variants | per-hop existence/status verification; dangling reported |
| Enumeration | catalog `COUNT` + full list | full-scan mention counts (labeled) | set semantics named; never counted from top-k |

## 6. Worked data flows

**"How many ECRs are in the system?"** → `list_documents(type="ECR")` → `{physical_files: 3, non_empty_revisions: 3, logical_ids: 3, preferred_ids: 3}` + full list (all Rev A, signed) → answer states set semantics + caveat from refs layer: "~138 ECR numbers are *referenced* in bodies; ~135 have no file" (exact numbers from `stats.json`). Zero retrieval.

**"What changed between Rev C and Rev D of the risk analysis?"** → catalog: RSK-P01-010 files = {A: obsolete, E: obsolete}, no C/D, `all_obsolete: true` → (P1) `get_revision_history` → C and D rows from rev E's history table, each with description + `Refer to ECR-444/570` → ECR-570 dangling → answer: change descriptions quoted with row locators; states the files don't exist and no active revision exists.

**"Find the BOM for the MX1"** → catalog: two BOM families → answer disambiguates: top-level assembly BOM-055 (candidates E/F/G, preferred G, basis: ECR-593 release statement) vs software BOMs BOM-079 (preferred M, basis: sw-version ordering, letter order contradicts) and successor BOM-101.

## 7. Code design (module layout)

```
src/agent/
  core.py          # make_agent(): tools + default system prompt (single choke point)
  prompts.py       # corpus briefing, playbook, citation contract           (new)
  tools.py         # @tool wrappers over CorpusStore, JSON in/out           (new)
  corpus/
    store.py       # CorpusStore(corpus_dir): artifact build/load lifecycle,
                   # actionable errors ("run scripts/build_corpus.py")      (new)
    naming.py      # tolerant filename grammar + ID normalizer              (new)
    ingest.py      # DOCX → blocks/rows/markdown/manifests (iter_inner_content) (new)
    refs.py        # overlapping-match ID extraction                        (new)
    search.py      # FTS5 index + query + snippet                           (new)
scripts/
  build_corpus.py  # medAIdata/*.docx → converted_md/ + corpus.db + stats.json
evals/
  conftest.py      # llm-marker gating (RUN_LLM_EVALS=1)                    (done)
  test_catalog.py  # Tier-1: invariants pinned from stats.json              (new)
  test_retrieval.py# Tier-2: acceptance-matrix retrieval cases              (new)
  test_agent_search.py # Tier-3 (gated): E2E + citation validator           (new)
```

## 8. Citation architecture — the evidence contract

Every tool result row carries a citation record:

```json
{
  "citation_id": "c7",
  "corpus_version": "mfst-3f9a1c",
  "doc_id": "RSK-P01-010", "rev": "E", "status": "obsolete",
  "locator": {"kind": "table_row", "table": 12, "row": 4, "section": "Sheet: Signoff"},
  "evidence_span": "D | moved DFMEA to RSK-P01-012 ... Refer to ECR-570",
  "content_hash": "sha1:ab12…"
}
```

Validated at separate levels (see `03-implementation.md §5`): locator validity (resolves against the row layer) · claim support (span actually entails the claim) · factual-claim coverage (uncited claims counted) · obsolete marking · count/absence claims backed by exhaustive set queries (checked via tool trace).

## 9. Roadmap — what changes at production scale

At 100k+ docs / live connectors: FTS5 → OpenSearch/pgvector; hybrid dense+BM25 with RRF + reranker (F9); manifest → DB with incremental connector sync; ACL filtering at the tool layer; gold set mined from the 2,601 production conversations; cached catalog fast-paths.
**What survives unchanged:** the deterministic contracts (count semantics, evidence spans, revision uncertainty, scoped abstention), the three-layer representation, catalog-first lifecycle, reference graph, agentic multi-hop. The backbone is the architecture; the index is an implementation detail.
