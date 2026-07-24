# Product Doc — Internal Search for the MedAI QMS Corpus

> Working draft. Feeds into the final `DESIGN.md`. Companion docs: `02-architecture.md`, `03-implementation.md`, `qa.md`.

**Central thesis:** *Every definitive claim is backed by a deterministic contract — set semantics for counts, evidence spans for citations, explicit uncertainty for revisions, and scoped abstention for compliance.*

## 1. Problem statement

Search is the **lowest-performing category** across Valkai's production customers, and every downstream workflow (analysis, creation, writing) degrades when it fails. Customers compare the product to ChatGPT and find it inferior for research tasks:

> "Current output less relevant and more superficial than ChatGPT... provides high-level statements vs. contextual, relevant insights."

This trial rebuilds **internal search** (a customer's own document corpus, accessed through a chat assistant) from scratch. Regulatory search and web search are out of scope. The starter repo is a barebones LangChain Deep Agents CLI agent with **no search infrastructure** — choosing and building it is the exercise.

## 2. Users

From production analysis (2,601 conversations):

| Persona | Primary need | Implication for search |
|---|---|---|
| Regulatory Affairs (largest) | Compliance requirements, cross-reference internal docs vs. health-authority requirements | Exact retrieval + coverage analysis + audit-grade citations + **scoped abstention** (no regulatory judgments without an authoritative clause set) |
| Quality & Manufacturing Engineers | Specific SOPs, work instructions, CAPAs by name/number | Known-item retrieval, revision awareness, typo tolerance |
| Medical Writers & R&D | Literature review, cross-referencing | Synthesis across documents with sources |
| General knowledge workers | Policies, meeting notes, quick lookups | Fast factual answers, exploratory browsing |

**Key product constraint:** in a regulated industry, *an unsourced answer is worse than no answer*. Every claim carries a citation that pins the exact evidence (doc ID + revision + row/section locator + quoted span). Honesty about what does **not** exist in the corpus is itself a product feature.

## 3. The corpus — verified facts that drive the design

189 `.docx` files, QMS for the fictional MedAI **MX1** portable X-ray system.

> All statistics below are **generated at ingest time into `stats.json`** and pinned by Tier-1 evals; they are reproduced here for the narrative but the build artifact is the source of truth (numbers must never be hand-maintained).

| Fact | Design consequence |
|---|---|
| Type distribution: VVPR 93 files, MEMO 40, PLN 21, RSK 10, BOM 6, ECR/ESF/TRA 3 each, 3P/VVAM/IFU 2 each, QSR/DR/DMR/DHF 1 each | Enumeration queries have large, type-defined answer sets → top-k retrieval structurally cannot answer them |
| VVPR: 93 physical files = 91 logical IDs = **73 non-empty logical records** (19 empty files, 1 text-identical duplicate, 1 ID with both revs empty) | Counts are ambiguous unless the system states *which set semantics* it is using (see §4 R7) |
| **Obsolete/signed status exists ONLY in filenames** (`-Obsolete` ×24, `_Obsolete` ×6; `signed` spelled 3 ways, ×62), never in body text | A body-text-only index (vector or keyword) cannot distinguish current from obsolete |
| **24 files (12.7%) have empty bodies**, incl. both IFU revisions and both revisions of VVPR-P01-214. The brief says *"Ignore all empty docs"* | Policy: catalog keeps them with `searchable=false`; **all default search/count/enumeration excludes them** and discloses the exclusion; they surface only in provenance/gap reporting |
| **35 files are Excel workbooks flattened to Word**; sheets padded to exactly 1000 rows (>90% empty cells); heavy `vMerge`/`gridSpan` merged cells; VVAM-P01-004_D ≈ 450k words | Markdown cannot represent merged tables losslessly → three-layer representation (raw DOCX = source of truth; structured rows = canonical; markdown = projection). Padding stripped with counts recorded |
| 0 images; **103 files carry 882 external hyperlinks, all dummy `example.com` targets** (signature-block "Digital Key" links) | No media pipeline needed; links recorded in manifests but carry no retrieval value |
| **Rev letter ≠ recency**: BOM-079 rev `_P` is software v3.4.0 while `_M` is the newer v4.0.0; the successor is a different ID (BOM-101 v4.0.1) | Revision resolution must distinguish three relations (rev-letter chain, sw-version lineage, cross-ID succession) and return **explicit uncertainty** instead of silently picking a "latest" |
| Hundreds of cited doc IDs have no file (P00 predecessor project, QSP/WI/QSF procedure layer, ~135 of ~138 cited ECR numbers, 3P-P01-16..28, sub-BOMs) — exact counts in `stats.json` | Reference resolution must handle dangling links; "not in corpus" must be a provable, versioned answer |
| A second ID namespace (PRD1.9, SRS-1.7, RSK_R230, TM-1.7...) carries the traceability graph in table cells, sometimes concatenated (`RSK_R230PRD20.9`) | Cross-doc analysis = exact-ID graph traversal (overlapping-match extraction), not semantic similarity |
| Typos in refs and filenames: `MEMO-MX1-665`, `DHF-P01-008`, `3P-P01-32 SGS` (missing dash), `Diagnositc`, `Tranch 2` | ID normalization + typo tolerance required |

**Built-in trap queries** (the brief's own examples are boobytrapped — evals must prove we found them):

- *"510(k) summary"* — no such file. The nearest evidence is PLN-P01-061_E
  (K231372 NSE history) and an `N/A` row in MEMO-P01-859 labeled `K241567 - MX1
  510k Clearance Letter`; the row is not the letter and does not by itself prove
  clearance.
- *"Rev C vs Rev D of the risk analysis"* — neither rev exists as a file (RSK-P01-010 has only `_A_Obsolete`, `_E-Obsolete`). The C→D descriptions survive in rev E's revision-history table ("moved DFMEA to RSK-P01-012... Refer to ECR-570").
- *"How many ECRs?"* — 3 files; ~138 distinct ECR numbers cited in bodies. Counts from retrieved chunks are guaranteed wrong.
- *"Find the BOM"* — **ambiguous**: BOM-055 is the top-level assembly BOM; BOM-079/BOM-101 are software BOMs. A professional answer disambiguates first, then resolves revision with stated evidence.
- *"21 CFR 820.30"* — literal appears in exactly one document, whose only revision is Obsolete (PLN-P01-058_D-Obsolete).
- *Electrical safety* — the report everything cites (3P-P01-28) doesn't exist; 3P-P01-33 exists but is verdict-only (criteria in an absent attachment).

## 4. Requirements

### Functional (mapped to the 7 query patterns)

| # | Pattern | Requirement | "Good" looks like |
|---|---|---|---|
| R1 | Known-item | Exact/fuzzy ID+title match; **disambiguate before resolving** (assembly vs software BOM); revision answer states its evidence basis or returns candidates; typo tolerance; "not in corpus, nearest evidence is X" fallback | BOM query → asks/covers both BOM families; BOM-055 preferred rev G *with basis* (ECR-593), or candidates E/F/G listed |
| R2 | Exploratory | Exhaustive, type-defined surveys; group/filter; obsolete/empty disclosed, excluded by default | "All risk docs" → RSK set + PLN-P01-063, statuses flagged, empties noted as excluded |
| R3 | Compliance cross-ref | **Two scoped outputs**: (a) *corpus reference coverage* — resolved/dangling/obsolete for a chosen anchor doc's references (deterministic); (b) *regulatory requirement coverage* — **only when an authoritative clause set is provided; otherwise abstain explicitly** | DHF-008 → "161/175 references resolve; 14 dangling (list)". For "everything required by 820.30": abstain from regulatory judgment; offer the snapshot-completeness report + the one (obsolete) doc citing the clause |
| R4 | Extraction & synthesis | Row/field-accurate extraction; tables row-integral with locators; exhaustive over the qualifying set (pagination, not top-k) | Action items: all four review records enumerated; each item quoted with row locator + open/closed field |
| R5 | Revision tracking | Revision chains with the 4-state status model; change payloads from revision-history tables + linked ECRs; non-existent revs stated | C→D answered from history rows, files' absence stated, both surviving revs marked obsolete |
| R6 | Cross-doc analysis | Follow reference chains with per-hop verification; surface gaps | Leakage: URRA → RSK_R230 → VVAM row → 3P-P01-33, flagging absent 3P-P01-28 |
| R7 | Enumeration & counting | Counts carry **explicit set semantics**, computed from the catalog, never from retrieval. Four defined counts: `physical_files`, `non_empty_revisions`, `logical_ids`, `preferred_ids` (current/preferred, non-empty) | "How many verification protocols?" → "73 non-empty logical VVPR records (93 physical files, 91 IDs; 19 empty files excluded per policy)" |

### Non-functional

- **Citations**: every factual claim binds to a citation record `{citation_id, corpus_version, doc_id, rev, locator (block/table/row), evidence_span, content_hash}` — machine-checkable at three levels (locator validity, claim support, claim coverage).
- **Honesty**: absence, emptiness, obsolescence, and ambiguity are first-class answer states.
- **Latency**: multi-second agentic answers acceptable (verifiability > speed).
- **Cost**: dev on cheapest capable model; evals provider-agnostic; LLM evals gated behind `RUN_LLM_EVALS=1`.
- **Extensibility**: another engineer can add a document type or tool in <1h.

## 5. Features

| ID | Feature | Description | Priority |
|---|---|---|---|
| F1 | Ingestion pipeline | Raw DOCX → structured blocks/rows (canonical, with table coordinates + merge context) + markdown projection + per-doc manifest + `stats.json` | P0 |
| F2 | Catalog & lifecycle | Revision chains; 4-state status (`obsolete` / `not_marked_obsolete` / `preferred_with_evidence` / `ambiguous`); three revision relations kept distinct; `searchable` flag policy | P0 |
| F3 | Retrieval backend | Layered: exact ID/title → catalog; fuzzy/alias → catalog; **BM25 (SQLite FTS5) → topical passage search**; pagination contract (`total`, `next_cursor`, `is_exhaustive`, `corpus_version`) | **P0** |
| F4 | Core tools | `list_documents`, `search_corpus`, `read_passages` (locator-addressed) | P0 |
| F5 | Evidence & citation contract | Citation records with locators + evidence spans + hashes; answer-side contract | P0 |
| F6 | Deterministic acceptance tests | R1–R7 matrix, Tier-1/2 (no LLM) + gated Tier-3 | P0 |
| F7 | Agent wiring | Tools into `create_deep_agent`; playbook prompt; tool-surface smoke test | P0 (last) |
| F8 | Reference graph + revision-history recovery | `trace_references`, `get_revision_history` | P1 (bonus) |
| F9 | Dense embeddings / hybrid RRF | Vocabulary bridging | P2 (roadmap) |
| F10 | Frontend citation display | React UI sources | P2 (not today) |

## 6. Plan — half-day build (order per review feedback)

| Stage | Time box | Deliverable | Exit criteria |
|---|---|---|---|
| S1 DOCX → structured rows + MD projection (F1) | 0:00–1:00 | `scripts/build_corpus.py`, `medAIdata/converted_md/`, `stats.json` | 189 files parsed; stats generated (not hand-filled); spot-check 3 traps |
| S2 SQLite catalog + FTS5 (F2, F3) | 1:00–1:45 | `corpus.db` with documents/rows/chunks(FTS5); explicit empty/revision/count semantics | Four count semantics queryable; `21 CFR 820.30` findable; obsolete filter works |
| S3 Core tools (F4) | 1:45–2:30 | `list_documents`, `search_corpus`, `read_passages` | Each answers its canonical query from a REPL, no LLM |
| S4 Evidence/citation contract (F5) | 2:30–3:00 | Citation records emitted by all tools; validator utility | Locator validity checker green on sample answers |
| S5 Deterministic acceptance tests (F6) | 3:00–3:45 | ≥1 test per R1–R7 from the acceptance matrix | Tier-1/2 green without any LLM call |
| S6 DeepAgent wiring + demo (F7) | 3:45–4:30 | prompt + tools wired; 4 demo queries | Demo dry-run passes; tool-surface smoke test green |
| Stretch | remaining | F8 reference graph, revision-history recovery | — |

**Deliberately not today:** dense retrieval, multi-agent orchestration, frontend work.

**Demo script:** (1) "Find the BOM for the MX1" → disambiguation + evidence-based revision; (2) "How many ECRs?" → count with set semantics + full ID list; (3) "All verification protocols" → four counts + grouped list, exclusions disclosed; (4) "Rev C vs D of the risk analysis" → honest trap handling. (Stretch: leakage trace; DHF **snapshot completeness** report — *not* framed as a regulatory-compliance verdict.)

## 7. Cost & effort estimation

**Model policy** (Anthropic keys configured in `.env`): search/tool-loop agent runs on **`anthropic:claude-sonnet-5`** (fast, cheap, strong tool use — repo default); synthesis-heavy answers and any LLM-judge evals on **`anthropic:claude-opus-4-8`** via `--model` / judge fixture; smoke tests on Haiku if needed.

**API cost** (initial estimate, not a measured result): an agentic query may use
5–15 tool calls and 30–80k input tokens.  The new 100-case runner records actual
provider token usage and supports category/case filters; exact USD cost remains
unreported until a versioned model-pricing table and a completed run exist.
All deterministic corpus/tool evals remain local and free.

**Effort**: 1 engineer × half day for P0 (S1 riskiest — filename irregularities + merged tables; mitigated by table-driven parser tests). F8 ≈ 45min each.

## 8. Goals & success criteria

1. All 7 query patterns handled on the example queries **including trap variants**, with correct abstention/uncertainty behavior.
2. Every definitive claim passes the deterministic contract checks (counts = catalog sets; citations = valid locators + spans; revisions = evidence or candidates; compliance = scoped or abstained).
3. Zero hallucinated counts/documents/citations (mechanically validated).
4. Evals encode the acceptance matrix and run deterministically by default (LLM tiers gated).
5. `DESIGN.md` articulates the tradeoffs (sources: this doc + `02-architecture.md` + `qa.md`).

## 9. Risks

| Risk | Mitigation |
|---|---|
| Filename parser misses a variant → wrong catalog | Table-driven edge cases + full-corpus parse-coverage assert |
| Merged-cell tables mis-extracted → wrong evidence rows | Keep raw DOCX authoritative; rows carry coordinates + merge context; spot-check giants |
| LLM ignores tool discipline (counts from snippets) | Prompt prohibitions + acceptance-matrix traps that fail loudly |
| Time overrun in S1 | Ship catalog + projection first; refine table extraction after S3 |
| Overfitting evals to known traps | Held-out paraphrases, ambiguous and no-answer cases in the matrix |
