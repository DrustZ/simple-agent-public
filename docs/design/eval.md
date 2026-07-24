# Evaluation Design

> How we measure "good" for internal search — offline, online, and under the
> constraint that life-science customer data is sensitive and no public gold
> set exists. The implemented harness lives in `evals/` (35 tests); this doc is
> the full design it instantiates.

## 1. Philosophy

1. **Evals are the executable spec.** Each requirement (R1–R7 + citations)
   has at least one test that fails loudly when the contract breaks. "What does
   good look like" is written as assertions, not prose.
2. **Deterministic-first pyramid.** The cheapest, most reliable signal comes
   from code, not model judgment. LLM-judged evals sit on top of a large
   deterministic base, never below it.
3. **Ground truth should be *derived*, not hand-labeled, wherever possible.**
   Counts, revision chains, dangling references, obsolete statuses are all
   computable from the corpus itself — this is what makes evaluation viable in
   a domain where you cannot ship data to labelers (see §6).
4. **Guard against overfitting to traps.** Known trap queries are development
   cases; held-out paraphrases, ambiguous, and no-answer cases keep us honest.

## 2. The implemented three-tier harness

**Maturity legend — be precise about what each item is** (a single assertion is
not a measured metric):
`[INV]` implemented invariant · `[CASE]` implemented single-case check ·
`[METRIC]` measured aggregate metric over a case set · `[BACKLOG]` designed,
not yet implemented.

| Tier | Tests | Ground truth | Cost / run | Runs |
|---|---|---|---|---|
| 1 — Catalog invariants | 11 | generated `stats.json` × independent recount of raw files | <1s, $0 | every `pytest`, CI |
| 2 — Acceptance matrix + regressions | 32 | expected doc/rev/row sets per pattern, forbidden results, exhaustiveness flags, adversarial-review regressions | <1s, $0 | every `pytest`, CI |
| 3 — E2E agent traps | 5 | parsed count claims, absence honesty, ghost-revision recovery, citation resolution | ~3–5 min, ~$1–2 | `RUN_LLM_EVALS=1`, pre-demo / nightly |

Design details worth defending:

- **Tier 1 pins generated numbers, not hand-typed ones.** Every statistic is
  recomputed at build (`stats.json`) and cross-checked against an independent
  recount (`glob` of raw files). A mismatch = ingestion regression, not a stale
  test.
- **Tier 3 assertion hygiene:** counts are parsed from the sentence that claims
  them (`counts_in_sentences_about`) — a naive `"3" in answer` false-passes on
  "138"; citations are regex-extracted and resolved against the catalog, so a
  hallucinated `[DOC Rev X]` fails even if the prose sounds right.
- **Gating:** Tier 3 is `@pytest.mark.llm` + `RUN_LLM_EVALS=1` so the default
  loop is free and deterministic (per the brief: suite must run on any
  provider — model string is a fixture parameter).

## 3. Metrics per query pattern

| Pattern | Metric | Threshold | Status (honest) |
|---|---|---|---|
| R1 known-item | top-1 accuracy on exact IDs; typo'd/fuzzy hit@2; preferred-revision accuracy (never obsolete unless asked) | 1.0 / hit@2 / 1.0 | `[CASE]` exact-ID, one typo case, BOM disambiguation; MRR over a query *set* is `[METRIC-BACKLOG]` |
| R2 exploratory | set precision & recall vs catalog-derived answer set (exact-set equality, catches false positives); exhaustiveness flag | exact set | `[CASE]` risk survey exact-set + SWV separability; multi-topic P/R aggregate is `[BACKLOG]` |
| R3 compliance | snapshot-completeness dangling detection; **abstention correctness** (no regulatory verdict without clause set) | required | `[CASE]` dangling refs + obsolete-literal; abstention asserted only in Tier 3 wording checks — rubric-based abstention eval `[BACKLOG]` |
| R4 extraction | anchor-recall across all four review records; row-integral locator readability | 1.0 | `[CASE]`; field-level exact-match extraction diff is `[BACKLOG]` |
| R5 revision | ghost-revision recovery (C/D from history rows, ECR refs); form-template lineage excluded | 1.0 | `[INV]`+`[CASE]` |
| R6 traceability | key-hop presence (URRA/VVAM cite RSK_R230; 3P-P01-28 dangling); typo-edge resolution | required | `[CASE]`; full gold-path recall computation is `[BACKLOG]` (needs a labeled path set) |
| R7 enumeration | exact count per set semantics; full ID list; pagination round-trip | exact | `[INV]`+`[CASE]` |
| Citations | locator validity; span-prefix integrity; obsolete marking | 1.0 | `[CASE]` locator validity incl. negative cases; span-hash *recomputation*, claim-support entailment, claim-coverage rate, tool-trace count checks — all `[BACKLOG]` (designed in §3.1) |

### 3.1 Claim-support judging `[BACKLOG]`

An `opus-4-8` judge scores each (claim, evidence_span) pair
`supports / partially / contradicts / unrelated`. Judge quality is itself
validated on ~30 human-audited pairs before trusting it (judge–human agreement
≥ 90% required — **judge calibration is part of the backlog, not assumed**);
judge runs are sampled to control cost. LLM-judge is used ONLY where
determinism can't reach: claim support and answer completeness — never for
counts or citation validity. This closes the known gap that a wrong claim
paired with a real document currently passes citation checks.

## 4. Cost, latency, and model-choice evaluation

**Instrumentation `[BACKLOG]`:** LangChain callbacks record per-query token
usage, tool-call count, wall-clock; the eval harness emits a `metrics.jsonl`
per run so cost regressions are diffable like test failures. (Not yet wired —
today's cost figures are estimates from observed runs, and should be labeled
as such until this lands.)

| What we track | Guardrail (fail the run if exceeded) |
|---|---|
| tool calls / query | R1/R7 ≤ 4; R4 ≤ 10; R6 ≤ 15 |
| input tokens / query | ≤ 120k (context discipline: pagination working) |
| $ / query (dev model) | R1/R7 ≤ $0.05; R6 ≤ $0.5 |
| p50 / p95 latency | pattern-specific; agentic p95 ≤ 90s |

**Model-choice methodology:** the current assignment is an **initial policy**,
to be validated by running the *same* fixed acceptance set across a model grid
and comparing pass rate, cost, and latency per role (Anthropic's own guidance:
benchmark on your actual task, don't extrapolate). The grid itself is
`[BACKLOG]`; today's choices rest on the Tier-3 runs we have:

| Role | Initial policy | Validation signal (planned grid) |
|---|---|---|
| tool loop (search agent) | sonnet-5 | Tier-3 pass rate + tool-discipline failures (counting from snippets) vs haiku-4.5 |
| synthesis / walkthrough | sonnet-5, opus-4-8 for demos | citation coverage + completeness on R4/R6 |
| judge | opus-4-8 | agreement with human audit set (calibration required before use) |
| embeddings (P2) | undecided | recall@20 on gold set; $/1M tokens; **residency** (see §6) |

**Technical-tradeoff evaluation (embedding vs lexical, ablations):** the same
Tier-2 matrix is the A/B harness. Retrieval backend is swappable behind
`CorpusStore.search()`; ablations run the matrix + a held-out
**vocabulary-mismatch set** (paraphrases sharing no keywords with targets,
e.g. "training effectiveness" → competency docs). Decision rule: add dense/RRF
only when the mismatch set shows ≥X% failures that BM25+aliases can't close —
measured, not assumed. Same harness later evaluates rerankers and chunking
variants (chunk size, row-group size) as one-variable ablations.

## 5. How to eval in general (the checklist we apply)

1. Define the contract per query pattern → write it as an assertion.
2. Derive ground truth from the data where possible; label only what you must.
3. Split: development traps vs held-out paraphrases/no-answer/ambiguous cases.
4. Version everything: eval set is pinned to `corpus_version`; a corpus change
   that shifts ground truth fails loudly instead of silently passing.
5. Deterministic tiers in CI on every commit; LLM tiers nightly + pre-release.
6. LLM-tier flakiness: ≤2 retries, then quorum-of-3 before declaring failure;
   track flake rate as its own metric.
7. Every production incident becomes a new eval case (regression ratchet).

## 6. Life-science reality: sensitive data, no public gold sets

Customer QMS/clinical corpora are confidential (often containing PHI/trade
secrets); you cannot crowdsource labels or ship data to external judges. Five
strategies, in the order we'd deploy them:

1. **Self-verifying evals from the customer's own corpus (biggest lever).**
   Tier-1/Tier-2 style ground truth — counts, revision chains, obsolete sets,
   dangling references, ID cross-reference recall — is *derivable
   deterministically from any corpus with no human labels and no data egress*.
   An eval-pack generator runs at ingest time per customer: "your corpus has
   N ECRs, these revision chains, these dangling refs" → auto-generated
   acceptance tests, per tenant, inside their boundary.
2. **Synthetic corpora with planted ground truth.** This trial's corpus is the
   template: generate a fictional-company corpus matching the real schema
   (doc types, revision conventions, flattened spreadsheets) and *plant* traps
   (ghost revisions, dangling refs, near-duplicate titles). Full ground truth
   by construction; safe to share, publish, and regression-test on.
3. **Small SME-labeled gold sets.** 50–200 (query → expected docs/rows) pairs
   labeled by the customer's own RA/quality staff during onboarding; expensive
   per item, so spent on the patterns machines can't self-derive (topical
   relevance, synthesis quality).
4. **In-boundary LLM judging.** Judge models run inside the customer VPC /
   approved cloud (Bedrock/Vertex private endpoints or self-hosted); no
   third-party egress. Judge prompts see evidence spans, not whole documents,
   minimizing exposure. Human audit sampling (~5%) keeps the judge honest.
5. **Production telemetry that never reads content.** Citation click-through,
   retry/rephrase rate, answer abandonment, thumbs, "no-answer" rate by
   pattern — content-free quality signals that work under any privacy regime,
   mined from conversation *metadata* (Valkai already analyzes conversations —
   2,601 in the brief — so the pipeline exists).

**Privacy constraints honored throughout:** evals run where the data lives;
eval artifacts (stats, failures) contain doc IDs and locators, not document
content; synthetic sets are the only thing that leaves the boundary.

## 7. Online / production evaluation

- **Shadow evals:** replay a sampled slice of real queries against a canary
  build; diff answers, citations, tool traces before rollout.
- **Canary invariants per sync:** after each connector sync, re-run the
  auto-generated eval pack (counts/chains) — catches ingestion drift the same
  day the corpus changes.
- **Pattern-level dashboards:** pass rates, cost, latency per R1–R7; a
  regression in one pattern (e.g. enumeration) is visible even when the
  aggregate looks fine.
- **Incident ratchet:** every "search failed me" report becomes a Tier-2/3
  case tied to the corpus snapshot that reproduced it.
