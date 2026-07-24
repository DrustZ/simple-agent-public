# Q&A — Why each technique, edge cases, alternatives, tradeoffs

> Defense cheat-sheet. Every answer traces back to the central thesis: **every definitive claim is backed by a deterministic contract — set semantics for counts, evidence spans for citations, explicit uncertainty for revisions, and scoped abstention for compliance.** Statistics come from the generated `stats.json`, never hand-maintained.

---

## A. Per query pattern

### Q1. Known-item ("Find the BOM for the MX1") — why catalog lookup first, and why disambiguate?
- **Choice:** parsed catalog (doc_id, rev, status) → **disambiguate the request** → resolve revision with stated evidence, or return candidates.
- **Why (edge cases):** "the BOM" matches two families — BOM-055 (top-level assembly, three coexisting non-obsolete revs E/F/G) and BOM-079/BOM-101 (software BOMs). A professional answer separates them. As built, the resolver returns BOM-055 as **`ambiguous` (candidates G/F/E, preferred_rev=None)** — `read_passages` defaults to candidate G *while explicitly flagging the ambiguity*; the deterministic upgrade to `preferred_with_evidence` via ECR corroboration (ECR-593's body states "BOM-055 updated to Rev G") is designed but not implemented — the agent can still surface that evidence itself via `get_revision_history`. BOM-079@M *is* resolved with evidence (sw-version ordering — the rev *letter* order contradicts). Obsolete status exists **only in filenames**, so body-text indexes can't even prefer current over obsolete.
- **Alternatives:** vector/BM25 over bodies (status-blind, family-blind); fuzzy filename match alone (no fallback for items that exist only as mentions, e.g. the 510(k)).
- **Tradeoff:** tolerant parser for an irregular grammar (10+ variant classes) — one-time cost, table-driven tests.

### Q2. Exploratory ("all risk documents") — why catalog filter + aliases, not top-k?
- **Choice:** exhaustive `list_documents` (type/title filters + alias table) with pagination; content search only for body-only topics.
- **Why:** the answer set is type-defined (RSK files + PLN-P01-063 that only title matching finds); 19 of 93 VVPRs are empty and invisible to any content index yet must be accounted for (disclosed as excluded per the brief's "ignore empty docs"); SWV manufacturing-tooling protocols embed identically to device protocols and pollute similarity results.
- **Tradeoff:** manual alias table (~15 entries) — transparent; embeddings generalize better at production scale (P2).

### Q3. Compliance ("does our DHF include everything required by 820.30?") — why scoped abstention?
- **Choice:** split the construct. (a) **Corpus reference coverage** (deterministic): anti-join DHF-008's checklist references against the catalog → resolved / dangling / obsolete-only. (b) **Regulatory requirement coverage**: requires an authoritative clause set we do not have — the literal `820.30` appears in exactly one document, whose only revision is Obsolete. Without a controlled clause list, the system **abstains from the regulatory verdict** and offers (a) plus the clause-citing docs with statuses.
- **Why:** the anti-join can only prove *snapshot completeness of references*, not *regulatory sufficiency*. Conflating them fabricates a compliance verdict — an audit finding for the largest persona (RA).
- **Alternatives:** let the LLM "reason about 820.30 from memory" (unverifiable, jurisdiction/version-sensitive); ship a built-in clause list (defensible product feature later — but it must be a *controlled input*, not model memory).
- **Tradeoff:** less impressive-sounding demo answer; the correct behavior in a regulated domain — and we say exactly what unlocks full coverage checking (customer-supplied clause set → another deterministic join).

### Q4. Extraction ("acceptance criteria for the electrical safety test") — why section-anchored lexical + row-integral reads?
- **Choice:** FTS5/exact on literal anchors ("Pass Criteria", "SUMMARY OF ACTION ITEMS") → `read_passages` returns whole rows with `(table,row)` locators, paginated to exhaustion.
- **Why:** anchors are recurring literals with near-perfect precision; fixed chunking separates Req-ID from Pass-Criteria from result. The trap: the cited report 3P-P01-28 doesn't exist; 3P-P01-33 is verdict-only with criteria in an absent attachment — the right answer *reports that*, which requires reference-following plus honest absence, not similarity.
- **Tradeoff:** row-integral reads cost tokens → locator-addressed pagination, `max_results` never silently truncates (`is_exhaustive` flag).

### Q5. Revision tracking ("what changed Rev C→D?") — why parse revision-history tables instead of diffing files?
- **Choice:** revision chain = filename revs ∪ history-table rows; change payloads from history descriptions + linked ECRs; 4-state status model.
- **Why:** neither Rev C nor D exists as a file (RSK-P01-010: only A and E, both Obsolete) — the C→D delta survives *only* as rows in rev E's history table. The only real C/D file pair (VVPR-P01-214) has two empty bodies, so file diffing fails there too.
- **Alternatives:** textual diff (needs both files non-empty — rare here); "semantic diff" via embeddings (no grounding).
- **Tradeoff:** depends on history tables being parsable — they are, in both doc populations; when absent we degrade to "files exist; no change description available".

### Q6. Cross-doc traceability — why graph traversal, not semantic search?
- **Choice:** reference edge list over two ID namespaces (doc IDs + requirement IDs), extracted with **overlapping-match** regex (`RSK_R230PRD20.9` concatenations — regression-tested: both IDs extract); agentic hop-by-hop walk verifying each hop (exists? status? empty?).
- **Why:** the verified chain URRA row → `RSK_R230` → VVAM row → 3P-P01-33 crosses documents that share almost no vocabulary. The **exact graph provides auditable guarantees** for the hop — dense retrieval could *assist candidate discovery* between vocabulary-disjoint hops, but cannot prove an edge exists or that a cited target is absent. Dangling edges are the *point*: each is a traceability gap an auditor wants surfaced.
- **Alternatives:** GraphRAG/LLM-extracted KG (hallucination-prone edges; ours are deterministic regex over exact IDs); Neo4j (edge table + SQL joins suffice at this fan-out).

### Q7. Enumeration — why is counting SQL-only, and which count?
- **Choice:** counts come from the catalog with **named set semantics** — `physical_files` / `non_empty_revisions` / `logical_ids` / `preferred_ids` — never from retrieval. Empty docs excluded by default (brief: "ignore all empty docs") but kept in the catalog (`searchable=false`) so exclusions are disclosed and provenance survives.
- **Why:** "how many verification protocols" has five defensible answers — **93 physical files / 74 non-empty revisions / 91 logical IDs / 73 non-empty logical IDs / 72 preferred IDs** (73 minus the obsolete-only VVPR-SWV-032) — an unqualified number is wrong no matter what. "How many ECRs": 3 files vs ~138 cited numbers; top-k context extrapolation is structurally hallucination.
- **Tradeoff:** verbose answers; that verbosity *is* the audit trail.

---

## B. Infrastructure choices

### Q8. Why three representation layers instead of "convert to markdown"?
- **Choice:** raw DOCX = source of truth; **structured blocks/rows with `(table,row,col)` coordinates + `gridSpan`/`vMerge` merge context = canonical search representation**; markdown = human/LLM/grep projection (explicitly lossy).
- **Why:** markdown cannot losslessly represent merged cells, which the 35 flattened workbooks are full of; naive "un-merge dedup" risks deleting legitimate repeated values, so merge metadata is recorded, never collapsed. Verified: 0 images; **103 files / 882 external links, all dummy `example.com`** — recorded in manifests, no media pipeline. Padding rows (sheets padded to exactly 1000 rows) are dropped from projections **with `rows_total/rows_kept` recorded**.
- **Alternatives:** pandoc/markitdown gfm (good baseline, no coordinates/merge context, we'd re-parse output); search raw XML (unreadable).
- **Tradeoff:** we own a ~250-line walker (public `iter_inner_content()` API, python-docx pinned `>=1.2,<2`) — it doubles as the structural parser the evidence contract needs.

### Q9. Why SQLite FTS5 for BM25 — and why is it P0, not P1?
- **Choice:** stdlib `sqlite3` + FTS5 (verified available): BM25 ranking, `snippet()`, and catalog joins (status/type filters + text match) in one SQL statement; `tokenize="unicode61 tokenchars '-_.'"` keeps `VVPR-P01-081` atomic.
- **Why P0:** `search_corpus` is a P0 tool and needs *specified* matching/ranking/snippet behavior — "grep" alone has no ranking and no fuzzy topical recall. The layered stack: exact ID/title → catalog; fuzzy alias → catalog; **topical passages → BM25**; traceability → graph; dense → P2.
- **Alternatives:** Elasticsearch (operationally heavy for one day/189 docs; right at 100k+); rank-bm25 (in-memory, no persistence/filters); Whoosh/tantivy (maintenance/FFI).

### Q10. Why not a vector database as the backbone?
- Stated precisely: **vector-only top-k retrieval cannot prove exact set membership** — it cannot produce a provably-complete enumeration, an anti-join ("what's missing"), or a status-filtered set, because (verified on this corpus) lifecycle lives only in filenames, 24 empty docs are unembeddable, and padded-row/device-log chunks pollute the index. None of this says embeddings are useless: they earn P2 for vocabulary bridging and candidate discovery, fused via RRF — they are simply never the *source of record* for counts, status, or existence claims.

### Q11. Why not stuff the whole corpus into a long context?
- Cleaned corpus ≈ 1.5–2M tokens — above practical limits, cost explodes per query, lost-in-the-middle degrades extraction, and there's no mechanical citation check. But *selective* context-stuffing is exactly what `read_passages` does — the difference is selection by catalog/graph first.

---

## C. Agent & orchestration

### Q12. Why agentic multi-step (find/grep/read) instead of one-shot RAG?
- Three patterns are inherently multi-hop; hops are exact-ID joins across vocabulary-disjoint documents. At 189 docs grep latency is trivial; the tool trace is an audit log (and the eval harness checks it — count claims must show a `list_documents` call).
- **Tradeoff:** 5–15 round-trips on hard queries; per NFR verifiability > speed; catalog fast-paths for cheap patterns.

### Q13. Why LLM-routed strategy instead of a query classifier?
- deepagents provides the loop; tool descriptions + hard rules route more robustly than a brittle intent classifier; misroutes are visible in traces and caught by the acceptance matrix.
- **Note:** deepagents built-ins (`ls/grep/read_file`) target a **virtual FS** and can't see the corpus; a tool-surface smoke test pins the exposed tool set, and write/delegate middleware is disabled where the API allows.

### Q14. Model policy — why Sonnet for search, Opus for synthesis/judge?
- The tool loop is many cheap, structured decisions (which tool, which ID) → `claude-sonnet-5`: fast, strong tool use, low cost. Synthesis over multi-doc evidence and claim-support judging reward deeper reasoning → `claude-opus-4-8`, used sparingly (final answers on demo, optional Tier-3 judge). Evals stay provider-agnostic (`--model` string).

---

## D. Contracts, citations & evals

### Q15. What makes a citation trustworthy rather than decorative?
- Full evidence contract per claim: `{citation_id, corpus_version, doc_id, rev, status, locator(kind/table/row/section), evidence_span, content_hash}`, with locators resolving against the **row layer** (never the markdown projection).
- Separately evaluated: (1) locator validity; (2) claim support — does the span entail the claim (optional gated Opus judge); (3) factual-claim citation coverage; (4) obsolete marking; (5) count/absence claims backed by exhaustive set queries, verified via the tool trace.
- **Why not just "(doc_id, rev) exists":** a wrong claim paired with a real document passes that check — existence validation alone is theater.

### Q16. Why an R1–R7 acceptance matrix instead of a handful of trap tests?
- Traps alone overfit — we'd be tuning to known answers. The matrix gives every pattern: query, expected (doc_id, rev), expected evidence rows, **forbidden claims**, expected tool path, metric + threshold (MRR, preferred-rev accuracy, typo accuracy, set precision/recall, exact count, row/field match, edge/path recall, citation support/coverage) — plus **held-out paraphrases, ambiguous, and no-answer cases**.
- Assertion hygiene: parse the asserted count bound to its subject (`assert "3" in answer` false-passes on 13/30/138) and require the full ID set.

### Q17. Why three eval tiers, and why gate the LLM tier?
- Tier 1 (catalog invariants, pinned from generated `stats.json` + independent recounts — numbers never hand-maintained), Tier 2 (acceptance-matrix retrieval) run deterministically and free on every `pytest`. Tier 3 (real agent E2E) costs money and is nondeterministic → `@pytest.mark.llm` + `RUN_LLM_EVALS=1` gate; provider-agnostic per the brief.

---

## E. Scale & production honesty

### Q18. This is scale-fitted to 189 docs — what breaks at 100k / SharePoint?
- Grep/FTS5 → OpenSearch/pgvector; hybrid dense+BM25 (RRF + reranker) becomes necessary; manifest → DB with incremental connector sync; ACLs at the tool layer; gold set mined from the 2,601 production conversations.
- **What survives:** the deterministic contracts, three-layer representation, catalog-first lifecycle, reference graph, agentic multi-hop, eval philosophy. The backbone is architecture; the index is an implementation detail.

### Q19. Why is "honest absence / uncertainty" a headline feature?
- The brief's own examples point at absent things (510(k) summary, Rev C/D, 3P-P01-28). In a QMS, a fabricated answer is an audit finding; "X does not exist in corpus version V; nearest evidence is Y [cite]" and "revision is ambiguous — candidates E/F/G, evidence for G: ECR-593" are the *correct product behaviors*, and only a closed-world, versioned catalog can prove them.

---

## F. Implementation decision trees (code-level choices, as built)

Each entry follows the ADR template: **scope → choice → rejected alternatives →
current evidence → known risks → switch trigger** (what measurement would make
us change the decision). These are the questions an interviewer asks pointing
at a specific line of code.

### F1. DOCX parsing: python-docx vs pandoc vs markitdown vs raw XML
- **Chose python-docx (`iter_inner_content()`, pinned `>=1.2,<2`).** We need block *order* (headings→tables), per-cell `gridSpan`/`vMerge`, row coordinates for locators, and padding-strip with counts — pandoc/markitdown produce text we'd have to re-parse and lose coordinates; raw XML is all control, no leverage.
- Tradeoff: one private touch (`table._tbl` iteration — no public per-cell merge API); isolated in `ingest.py` with a comment, version-pinned.

### F2. Canonical store: files (JSONL + manifests) + SQLite, not one database
- **Chose hybrid.** Files are greppable/diffable during development and demos (`grep -r "ECR-570" converted_md/`); SQLite is a *rebuildable cache* keyed by `corpus_version` (auto-rebuilds on mismatch — `_index_fresh()`). Debuggability under interview time pressure was a first-class requirement.
- Alternatives: everything-in-SQLite (opaque, harder to inspect), everything-in-files (no BM25, no fast joins).
- Tradeoff: data exists twice; acceptable because the DB is derived and disposable.

### F3. Search backend: SQLite FTS5 external-content table
- **Chose FTS5 with `content='chunk_store'`** so BM25 + `snippet()` come free while the plain `chunk_store` table serves LIKE fallback (odd punctuation like `510(k)`) and metadata filtering (`file_status`, `doc_type`) in the same SQL statement. `tokenize="unicode61 tokenchars '-_.'"` keeps `VVPR-P01-081` and `820.30` atomic — the single highest-leverage config line in the system.
- Alternatives: rank-bm25 (in-memory, no filters/persistence), Whoosh (unmaintained), Elasticsearch (a server for 189 docs), embeddings-first (see Q10).
- Tradeoff: FTS5 MATCH has its own query syntax → we sanitize (quote every term), retry AND→OR, then LIKE-fallback. Three layers instead of one, but no query can 500.

### F4. Chunking: sections ~1800 chars + row-groups of 10
- **Why not fixed 512 tokens:** shreds acceptance-criteria rows (Req-ID separated from its Pass-Criteria/result) and revision-history rows — the exact evidence units our citations point at.
- **Why row-groups of 10 (not per-row):** per-row = 94,531 FTS entries of mostly short cells — index bloat and snippet noise; groups keep BM25 stats sane while the locator (`t:2:r:0-9`) still narrows to a 10-row window that `read_passages` refines to exact rows.
- Tradeoff: a group locator is a range, not a row — acceptable because reads are row-addressed afterwards.

### F5. Device-log appendices: fenced + excluded from index, still readable
- Raw timestamped log dumps in VVPR appendices would dominate BM25 statistics (thousands of near-identical lines). They stay in `document.md` inside a marked fence (readable on demand via `read_passages`), skipped by `_iter_md_sections` at index time.
- Alternative rejected: deleting them (violates "projection is lossy but the row/file layers are complete").

### F6. Revision resolution: computed 4-state in ingest, not at query time, not by the LLM
- Resolution (`all_obsolete | preferred_with_evidence | ambiguous`) is computed once, deterministically, with a recorded `basis` string; tools *surface* it, the model *presents* it. LLM-decided currency would be unauditable; query-time computation would re-derive constants on every call.
- The `basis` string is a product feature: "preferred M — sw_version ordering (P=v3.4.0, M=v4.0.0); rev-letter order not trusted" is the sentence the user needs.

### F7. Tool surface: 5 tools, not 1 mega-tool, not 10 micro-tools
- One tool per *intent* (enumerate / find passages / read / revision forensics / graph walk) so the docstrings carry the contracts ("the ONLY valid source for counts") and the tool trace reads like an audit log.
- Mega-tool ("query(sql_like)") pushes correctness into prompt engineering; micro-tools (separate `count_documents`, `get_section`, ...) multiply round-trips — each hop costs latency in the loop.
- **deepagents built-ins — current state, stated precisely:** the built-ins (virtual-FS `ls/grep`, `write_todos`, `task`) remain enabled; planning is useful and the virtual FS can't touch the corpus. `test_tool_surface_pinned` pins our `CORE_TOOLS` set only — it does NOT introspect the compiled agent's full tool surface (known limitation). deepagents' **Profiles** mechanism is the documented way to explicitly exclude built-ins (write/delegate) — that hardening plus a compiled-surface assertion is backlog. Risk accepted for the trial: the prompt forbids using built-ins for corpus work; switch trigger: any Tier-3 trace showing the agent touching the virtual FS for corpus questions.

### F8. SQLite threading: `check_same_thread=False` on a read-only connection
- Found via Tier-3 (LangGraph executes tools on worker threads → `ProgrammingError`). Options: thread-local connections (more code, no benefit read-only), serializing tool calls (kills parallel tool use), `check_same_thread=False` (safe: the connection is read-only after build; writes happen in `build_index` on its own connection).
- This bug is a talking point: the *deterministic* tiers can't catch it — only the E2E tier exercises the real execution model. That's why Tier 3 exists.

### F9. Store lifecycle: `lru_cache` singleton for tools, explicit instance for evals
- Tools share one `CorpusStore` (index built once per process); evals construct their own against the fixture dir. A DI framework would be ceremony; a module-global would make tests order-dependent.

### F10. Citation spans: 300 chars + `sha1[:12]` content hash
- Span long enough for a human to verify the claim, short enough to keep tool outputs inside context budgets; the hash pins *what was quoted* so span tampering/drift is detectable (`locator_valid` + hash check in evals). Full-row JSON in citations was rejected: 10× token cost for no verification gain.

### F11. Pagination cursors: char/line offsets (`o:`, `b:`, `r:`), not tokens
- Token-based budgeting would rely on transitive `tiktoken` (P1 feedback) and vary by model; offset cursors are deterministic, resumable, and model-agnostic. Every paged response carries `total` + `is_exhaustive` so "all X" questions have a defined completion condition.

### F12. Fuzzy matching: stdlib `difflib` at 189 docs
- Typo tolerance ("verifcation plan") = per-token best-ratio ≥0.85 + ID similarity. rapidfuzz is 100× faster but a dependency we don't need at this scale; embeddings for typos is a cannon for a fly. At product scale: rapidfuzz + trigram index (extension.md).

### F13. Model policy: sonnet-5 in the loop, opus-4-8 for synthesis/judge
- **Initial policy, not a measured grid result** (the grid is backlog — eval.md §4): the tool loop is many small structured decisions where sonnet-5 held discipline in our Tier-3 runs; opus-4-8 reserved for walkthrough-quality synthesis and (once calibrated) claim-support judging. Validation plan: same fixed acceptance set across the model grid, compare pass rate / cost / latency per role. Provider-agnostic via `model_str` (`--model` flag end-to-end).

### F14. Ambiguity UX: return candidates + basis; agent reads best candidate with a warning
- `read_passages("BOM-055")` doesn't refuse — it reads G *and* says "revision ambiguous — candidates [G,F,E]; rev-letter ranking unverified". Refusing on every ambiguity is unusable; silently picking is dishonest; warn-and-proceed matches how a quality engineer actually works.

### F15. Reference edges: regex + normalization at ingest, no LLM extraction
- Deterministic, reproducible, and wrong in *visible* ways (a missed typo variant shows up as a dangling ref you can inspect), vs LLM extraction which is wrong in invisible ways. `TYPO_MAP` is deliberately explicit and reviewable — in a QMS you want the normalization table to be an auditable artifact.
