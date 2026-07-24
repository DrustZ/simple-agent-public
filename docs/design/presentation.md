# Presentation Playbook — walkthrough, dimension coverage, known gaps

> How to run the demo, how each of the five evaluation dimensions is evidenced,
> and the honest gap list. Companion: `DESIGN.md` (summary), `qa.md` (per-decision
> defense), `eval.md` (measurement design).

## 1. Demo runbook (15–20 min)

Setup (before the walkthrough): `uv run serve` (terminal 1);
`cd frontend && PATH="/opt/homebrew/opt/node@22/bin:$PATH" npm run dev`
(terminal 2); open http://localhost:3000. Fallback if the UI misbehaves:
`uv run chat` shows the same tool trace in the terminal.

Suggested sequence (buttons are in the UI sidebar):

| # | Query | What to point at |
|---|---|---|
| 1 | How many ECRs are in the system? | Both count readings (3 files / 138 referenced / 135 dangling), set-semantics sentence, activity panel shows `list_documents` + census — *"the count comes from a catalog, not from retrieval"* |
| 2 | What changed between Rev C and Rev D of the risk analysis? | Neither file exists, both survivors Obsolete — answer recovered from rev E's history rows with row-level citations; click the citation → viewer opens at the highlighted row |
| 3 | Where is the 510(k) summary? | Honest absence + nearest evidence (K231372 NSE history; an `N/A` K241567 “Clearance Letter” row, not the letter itself); *"absence is provable because the catalog is closed-world"* |
| 4 | Trace electrical leakage testing from the risk file to the verification report | Watch the multi-hop tool timeline; chain ends at 3P-P01-33 with 3P-P01-28 flagged DANGLING (10 incoming document/revision edges; 179 mentions in RSK-P01-013) and VVPR-P01-165 flagged empty |
| 5 | Find the Bill of Materials for the MX1 | Disambiguation (assembly vs software BOM), `ambiguous` with candidates + basis, BOM-079 resolved by sw-version *against* rev-letter order |
| 6 | Does our DHF include everything required by 21 CFR 820.30? | Scoped abstention: snapshot-completeness report (21 outgoing dangling targets) but **no regulatory verdict** — *"in this industry a fabricated compliance verdict is an audit finding"* |

Then show the free eval run live: `uv run pytest evals/ -q`; report the counts
from that command rather than a copied number. The 11 focused LLM cases and 100
full agentic cases are explicitly gated and appear as skips by default.

## 2. Dimension-by-dimension: how each is met, how to talk about it

### D1 Search Quality
- **Mechanism:** layered retrieval — catalog (exact/fuzzy/alias) → FTS5 BM25
  passages → reference-graph traversal; LLM routes via a playbook prompt.
- **Ambiguity:** surfaced, not hidden — BOM families disambiguated; revision
  ambiguity returns candidates + basis (4-state model).
- **Typos/partial info:** tolerant filename grammar, TYPO_MAP for in-body
  citation typos, difflib fuzzy resolve with **alias-type expansion** (the BOMs
  are titled "Top-level assembly" — "bill of materials" still resolves).
- **Evidence:** `evals/test_brief_queries.py` maps every brief query (B1–B14)
  to a deterministic test; 10 held-out queries were answered through the web
  UI's own endpoint at 10/10 after fixes.
- **Talk track:** "No single retrieval mode aces all seven patterns — that's
  why the backbone is a catalog with search as a subordinate tool, not a
  vector index with everything funneled through top-k."

### D2 Citations
- **Mechanism:** citations are *records*, not strings — {citation_id,
  corpus_version, doc_id, rev, status, row/section locator, evidence_span,
  content_hash} emitted by every tool; the prompt contract places them
  immediately after the claim they support; the UI renders numbered [n]
  references that **open the document at the highlighted row**.
- **Evidence:** locator validity is machine-checked (incl. negative cases);
  Tier-3 extracts citations from live answers and resolves each against the
  catalog; obsolete sources must carry an explicit marker.
- **Talk track:** "A citation you can click through to the exact table row is
  the difference between decoration and verification. And existence/absence
  claims must be tool-verified — we found and fixed a case where the agent
  pattern-guessed that ECR-593 had no file."

### D3 Architecture Decisions
- **Where it lives:** `DESIGN.md` (summary + decision table), `02-architecture.md`
  (8 ADRs with rejected alternatives), `qa.md` (per-decision: scope → choice →
  rejected → evidence → risks → switch trigger).
- **Key tradeoffs to narrate:** three-layer representation (markdown is a lossy
  projection; evidence lives in the row layer); FTS5-over-vector *for this
  corpus* with measured switch triggers (vocabulary-mismatch eval set);
  chunking by structure not size; deterministic lifecycle resolution vs
  LLM-decided currency; agentic multi-hop vs one-shot RAG.
- **Talk track:** lead with corpus forensics — every decision cites a verified
  corpus fact, not a preference. "The filename is the metadata; table cells are
  the relations; absence is an answer."

### D4 Evals
- **Shape:** deterministic-first pyramid — legacy corpus/tool checks plus
  agentic contract, grader-adversarial, retry/trace, and report checks run on
  every `pytest`; 11 focused LLM tests plus the 100-case full agentic pack are
  separately gated. The pack includes typo/paraphrase/no-answer/adversarial
  cases; a frozen development vs
  held-out split is still future work. Maturity labels ([INV]/[CASE]/[METRIC]/
  [BACKLOG]) keep claims honest.
- **Production story** (eval.md §6): ground truth *derived from the customer's
  own corpus* (counts, chains, dangling refs) → auto-generated per-tenant eval
  packs that run in-boundary — the answer to "no public gold data in life
  sciences".
- **Talk track:** "Evals are the executable spec: every example query in your
  brief has a named test, and the numbers are generated at build time, never
  hand-maintained."

### D5 Code Quality
- **Structure:** `corpus/` package (naming / ingest / refs / search / store)
  behind a single `CorpusStore` facade; tools are thin JSON wrappers; one
  choke point (`make_agent`) feeds CLI, server, and evals.
- **Edge cases:** the gotchas checklist is code — 10+ filename variants,
  merged-cell metadata preserved, LIKE-escaping, structured tool errors for
  malformed LLM args, thread-safe index build.
- **Process evidence:** an adversarial review (30 agents, execution-verified
  findings) produced 18 confirmed defects — all fixed with named regression
  tests. Mention this: finding your own bugs systematically *is* code quality.

## 3. Honest gap list (say these before they're asked)

1. **Semantic claim-support entailment is not machine-checked.** The validator
   now re-reads the source and recomputes span hashes (fabricated spans and
   tampered hashes fail), but whether the span *semantically entails* the claim
   still needs the designed judge (opus + human calibration, eval.md §3.1).
2. **Vocabulary-mismatch recall is thin** — no dense retrieval; alias table is
   ~15 entries. Switch trigger defined: a held-out paraphrase set failing over
   BM25+aliases justifies embeddings + RRF (P2).
3. **Dates** — header effective-dates are now extracted at ingest (129 docs)
   but not yet a queryable catalog field, so "ECRs filed in the last year"
   still resolves by reading content. Backlog: promote dates to the catalog.
4. **Aggregate metrics** (MRR over query sets, path recall, metrics.jsonl cost
   instrumentation, model grid) are designed with thresholds but not yet
   measured — current model policy is initial, not grid-validated.
5. **deepagents built-ins** remain enabled — the compiled agent exposes ~14
   tools (ours + virtual-FS/planning built-ins); the smoke test pins only
   CORE_TOOLS. Excluding write/delegate via Profiles + compiled-surface
   pinning is backlog.
6. **BOM-055 ECR corroboration** — resolver reports `ambiguous` by design;
   auto-upgrading via ECR-593's release statement is a designed, unimplemented
   refinement (the agent surfaces the evidence itself today).
7. **Dev server posture** — single-tenant, no auth, CORS=* ; the SearchContext/
   ACL design for production is in `extension.md`, not in code.
8. **Paragraph-level provenance is heading-scoped** — reference-edge samples
   from prose carry section-level locators (`s:<heading>`), not block-exact
   ones; table-cell provenance (the load-bearing kind) is row-exact.

## 4. Deliverables checklist (brief §Deliverables)

| Deliverable | Status |
|---|---|
| Working fork/branch with implementation | branch `search-implementation` (src/agent/corpus, tools, prompts, server, frontend) |
| `DESIGN.md` — approach, tradeoffs, with-more-time | ✅ + docs/design/* (product, architecture, implementation, qa, eval, extension, this file) |
| Evals covering the query patterns | ✅ B1–B14 deterministic mapping + 100-case agentic E2E pack (10 categories × 10) |
| Live walkthrough + demo | §1 runbook; web UI with activity timeline + clickable citations; CLI fallback |
