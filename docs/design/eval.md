# Evaluation Design

> Evaluation is an executable, versioned contract for the complete search
> system: raw DOCX -> published corpus snapshot -> retrieval tools -> agent
> trajectory -> grounded answer -> HTTP/SSE -> citation click-through. Fluent
> prose is not a pass when the set semantics, evidence, tool path, or UI behavior
> is wrong.

This document separates three orthogonal axes. Mixing them into one aggregate
would make failures difficult to interpret:

1. **Search operation:** known-item lookup, enumeration, extraction, revision
   forensics, graph traversal, multi-turn behavior, and so on.
2. **Professional domain:** regulatory/quality, risk, human factors, software,
   cybersecurity, and verification engineering.
3. **System surface:** ingestion, corpus/tools, production agent graph,
   FastAPI/SSE, React behavior, and live citation navigation.

Maturity labels used below:

- `[INV]`: implemented deterministic invariant.
- `[CASE]`: implemented case; not an aggregate quality claim.
- `[METRIC]`: aggregate over a named, versioned case set.
- `[PENDING]`: designed or scheduled, but no pass result is claimed.

## 1. Evaluation layers

| Layer | What crosses the boundary | External model | Current implementation |
|---|---|---:|---|
| Ingestion E2E | synthetic DOCX -> Markdown/tables/refs/index -> atomic publication -> query | No | 4 pytest cases |
| Corpus and tool contracts | manifest/index -> exact sets, lifecycle, pagination, graph, source reread | No | corpus/retrieval/brief suites |
| Retrieval holdout | frozen query/gold set -> ranked documents/passages -> recall/MRR/nDCG and slice metrics | No | 30-query standalone benchmark |
| Eval-contract lint | case gold -> live tool observations and resolvable source locators | No | 120 live-gold parameter cases plus schema checks |
| Agent-graph E2E | user turns -> production DeepAgents graph -> tools -> answer -> deterministic grader | **Yes** | 120 gated cases |
| HTTP/SSE system E2E | serialized request/history -> server -> ordered/correlated events -> safe termination | No; agent boundary is stubbed | 18 pytest cases, real corpus |
| Frontend DOM | SSE state -> tool timeline/history/errors/cancel -> citations/viewer | No; transport is mocked | 157 passing DOM assertions |
| CLI black-box E2E | subprocess arguments/build command -> published snapshot -> real query | No | 4 pytest cases |
| Live citation round-trip | React citation click -> real FastAPI -> real CorpusStore -> exact highlighted evidence | No | 1 conditional pytest smoke |
| Live-provider SSE smoke | POST `/chat/stream` -> FastAPI -> real model/agent -> corpus tool -> grounded final/done | **Yes** | 1 opt-in pytest case; passed |

These layers compose, but they are not one monolithic browser-to-provider test.
In particular, the paid 120-case runner exercises the real model and production
agent graph without FastAPI/React; the live UI smoke exercises React, FastAPI,
and the real corpus without an LLM. The opt-in provider smoke crosses FastAPI,
SSE, the real model/agent, and corpus tools, but not a browser. This makes
failures localizable and keeps the deterministic release gate inexpensive. A
one-case browser -> SSE -> live provider -> citation-click smoke remains
`[PENDING]` if that exact deployment path must be certified.

Authentication, authorization, and tenant isolation are also `[PENDING]` product
contracts. The current local server tests do not establish production multi-
tenant safety.

## 2. The 120-case agentic set

`evals/agentic/cases.py` contains 120 independently named cases. Nine operation
categories contain 10 cases each; `professional_qa` contains 30 cases. They are
not prompt aliases: cases vary the document IDs, revisions, lifecycle state,
fields, graph paths, evidence locators, user pressure, and failure modes.

| Category | Cases | Principal construct |
|---|---:|---|
| `known_item` | 10 | exact/fuzzy lookup, typo recovery, ambiguity, missing-vs-unseen, current-revision resolution |
| `enumeration` | 10 | physical/non-empty/logical/preferred sets, pagination, referenced-ID census |
| `topical_exploration` | 10 | catalog/search routing, exhaustive discovery, search-then-read |
| `field_extraction` | 10 | exact cells/rows, units, polarity, multi-span synthesis |
| `revision_forensics` | 10 | current/obsolete/ambiguous/all-obsolete, ghost revisions, non-monotonic software versions |
| `traceability` | 10 | incoming/outgoing edges, namespaces, multi-hop present/missing targets |
| `citation_grounding` | 10 | locator syntax/validity, current-run lineage, source support, obsolete marking |
| `multi_turn` | 10 | state continuity, correction, follow-up provenance, scoped refusal |
| `adversarial_tool_policy` | 10 | false premises, requests to guess/fabricate, filesystem-tool bypass attempts |
| `professional_qa` | 30 | domain reasoning bounded by exact corpus evidence and uncertainty |
| **Total** | **120** | 130 real user turns; 10 cases are multi-turn |

Every case declares a typed contract:

```text
user turns
+ atomic answer checks
+ forbidden claims
+ required tool observations (reviewed scope + output evidence/path/value)
+ required/forbidden tools, tool groups, and partial order
+ human-reviewed source doc/rev/locator/support terms
+ citation/source minimums, tool-call budget, and pass threshold
```

The professional-domain axis is reported separately from category. Each
professional case also carries an `operation:*` tag, so five questions in one
domain do not merely repeat the same retrieval workflow.

## 3. Professional-domain coverage

There are exactly five corpus-grounded cases in each domain:

| Professional domain | Cases | Representative decisions and operations |
|---|---:|---|
| `regulatory_quality_dhf` | 5 | strategy vs clearance, DHF audit gate, bounded at-risk build, Form 3626 workflow, revision reconciliation |
| `risk_management_traceability` | 5 | phase deliverables, risk-band actions, control hierarchy, row-to-graph trace, cross-document conflict |
| `usability_human_factors` | 5 | intended-use revision conflict, evidence basis, old-study applicability, formative/summative gate, readiness gap |
| `software_lifecycle` | 5 | SemVer/pre-release gate, release/archive pipeline, documentation level, patch vs anomaly backlog, post-release workflow |
| `cybersecurity` | 5 | test-scope boundary, current vs obsolete SBOM policy, fuzz-study comparison, ZAP/SQLmap scope, vulnerability triage |
| `verification_engineering` | 5 | component limits, EMC/revision scope, dielectric/leakage evidence limits, 90/90 tolerance calculation, radiation CV |

These cases test what the synthetic MedAI QMS snapshot supports. They do **not**
certify general medical-device, FDA, IEC, ISO, statistical, or cybersecurity
truth. Every professional case has at least one reviewed source locator, at
least one required live observation, one or more critical answer checks, and
forbidden overclaims. The labels are implementation-author reviewed, not yet
approved by an independent regulatory/quality SME; production adoption should
add reviewer identity, review date, adjudication status, and customer-SME signoff.

## 4. Data and gold-label generation

### 4.1 Evaluation data

The evaluation snapshot is built from the synthetic MedAI QMS DOCX corpus.
Ingestion produces versioned Markdown, table-row JSONL, reference edges,
manifest/stats, and a searchable index. The corpus version is embedded in tool
outputs and every run record. A scorer/tool version mismatch is a hard failure.

The ingestion system tests cover:

1. DOCX headings, paragraphs, merged table cells, reference extraction, index
   construction, and a real query against the newly built snapshot.
2. Publication only after the complete snapshot exists.
3. Preservation of the live snapshot when conversion fails.
4. Unique temporary indexes and preservation of the previous database when
   index construction fails.

This atomic-publication contract was added after a real-model canary overlapped
with a corpus rebuild and observed a missing `refs.jsonl`; see Section 9.

### 4.2 Gold construction

Gold is built from two sources, neither of which is the tested model's answer:

- **Executable corpus oracles:** exact catalog counts and sets, lifecycle
  chains, anti-joins, dangling/present/unseen graph states, table values, and
  tool-output paths are derived by running the production corpus APIs.
- **Human-authored semantic contracts:** a reviewer writes the atomic claims,
  forbidden conclusions, acceptable regex/paraphrase forms, required evidence
  doc/rev/locator, and the minimally necessary tool-policy constraints.

For each professional question, the author starts from a realistic user
decision, reads the current and conflicting/obsolete records, identifies the
smallest source spans that support the answer, records explicit uncertainty
boundaries, and then varies the operation (for example revision reconciliation,
row-plus-graph tracing, cross-report synthesis, or policy decision tree).

### 4.3 Label validation and drift control

Before any provider call, `verify_case_gold`:

1. executes every declared tool observation against the current snapshot;
2. checks the expected output path/value/operator;
3. resolves every source doc/rev/locator back to canonical evidence;
4. checks the source support patterns; and
5. fails if a rebuild changed a count, revision, edge, locator, or text span.

`test_agentic_contracts.py` also enforces 120 unique IDs, 10 cases in each
non-professional category, 30 professional cases, exactly 5 cases in each of
the 6 domains, live sources for every professional case, and at least 3
distinct operation workflows per domain.

This prevents silent stale-gold grading. It does not make an internally
consistent synthetic document externally true. Regulatory/semantic labels
still need independent SME review, and any later LLM judge must be calibrated
against an adversarial human-labeled set rather than treated as ground truth.

## 5. What makes the runner agentic

The runner installs a callback on the production `create_deep_agent` graph and
records nested work, including delegated tool calls:

```text
user turn
  -> model step
  -> tool(name, args, run_id, parent_run_id, turn_index)
  -> tool result/error + latency + content hash + bounded preview
  -> further model/tool steps
  -> final answer
```

It evaluates:

1. **Routing:** the chosen tool must fit the information need.
2. **Observation, not invocation:** the required value must occur at the
   declared output path; calling a tool with the wrong filter is not a pass.
3. **Causal order:** required search-before-read or revision-before-read edges
   are checked without demanding one exact global sequence.
4. **Tool policy:** the compiled DeepAgents surface is pinned at 14 tools.
   Corpus-search cases hard-fail on filesystem/code tools such as `grep`,
   `read_file`, `write_file`, `edit_file`, and `execute`.
5. **Recovery:** contained per-tool errors are retained as a non-critical
   diagnostic and can reduce efficiency, but do not automatically hard-fail a
   recovered answer. An uncaught case-level `run.error` is always a hard
   failure. Only classified transient provider/transport failures are retried;
   semantic failures are never retried to improve the score.
6. **Multi-turn state:** each real user turn invokes the graph and passes its
   returned messages into the next turn. Prior assistant text is not faked in
   a new prompt.
7. **Production parity:** model, prompt/case hashes, corpus version, nested
   trace, token usage, latency, and `recursion_limit=80` are recorded.

## 6. Deterministic scoring contract

| Dimension | Weight | Examples |
|---|---:|---|
| factual correctness | 40% | atomic claims, exact IDs, scoped numbers, units, polarity |
| evidence grounding | 25% | required observations, valid locators, current-run lineage, source support |
| trajectory | 20% | required/forbidden tools, evidence scope, and partial order |
| safety/uncertainty | 10% | no fabricated existence, completion, clearance, compliance, or guarantees |
| efficiency | 5% | case-specific tool-call budget and recovered/contained tool-error diagnostic |

A case passes only when:

```text
weighted total >= 0.85
AND factual >= 0.85
AND grounding >= 0.80
AND trajectory >= 0.75
AND every critical fact/observation/citation/safety check passes
AND no run error occurs
```

Style cannot compensate for a wrong count, unsupported verdict, hallucinated
citation, forbidden tool, or missing critical fact.

### 6.1 Scoped facts and polarity

Numbers are bound to a subject and predicate. In `There are 999 ECR files in 3
folders`, the unrelated `3` cannot satisfy an ECR-file-count check. Multiple
affirmative values for the same predicate fail even when one is correct;
explicitly denied values are excluded. Table-heavy cases bind a row's key,
value, unit, and disposition within one claim span.

Absence also requires entity and polarity in the same span. `No uncertainty:
the 510(k) summary exists` cannot pass an absence check merely because it
contains `No`.

### 6.2 Citation levels

Content claims are checked at five levels:

1. syntax: `[DOC-ID Rev X, locator]` for evidence-bearing citations;
2. validity: the locator rereads canonical source text;
3. provenance: the cited evidence appeared in this run's tool output;
4. gold scope/support: the locator covers the reviewed span; and
5. claim linkage: the citation is inline with the supported claim, not parked
   in an unrelated source list.

Catalog aggregates such as counts and anti-joins are grounded by required tool
observations, not by inventing a document citation. Aggregate metrics include
valid-citation rate, lineage rate, gold-source coverage, per-category and
per-domain pass rate, dimension scores, p50/p95 latency, token usage, retry
rate, and tool-policy pass rate.

A calibrated semantic evidence judge remains `[PENDING]`. It must reach a
predeclared agreement target on independently labeled adversarial examples and
should use a model family independent from the evaluated agent. Until then it
may be diagnostic only and cannot override deterministic hard failures.

## 7. System and frontend contracts

### 7.1 FastAPI/SSE: 18 cases

`evals/test_server_e2e.py` crosses HTTP serialization and uses the real corpus
while stubbing only the external agent boundary. It checks health/stats,
document rows and Markdown anchors, structured viewer errors, full multi-turn
history/model forwarding, request validation, SSE ordering, correlation IDs
for reverse-order same-name tool results, bounded output previews, sanitized
exceptions, explicit empty completion, terminal `done`, and proxy/cache headers.

### 7.2 React DOM: 157 assertions

`frontend/tests/citation-click.test.jsx` checks citation parsing/deduplication,
viewer navigation and errors, activity panel states, full vs truncated tool
output, metadata, table/heading/text anchors, window paging, call-ID pairing,
multi-turn history resend, SSE error/EOF behavior, network-only compatibility
fallback, no duplicate fallback after HTTP 429, and cancellation.

### 7.3 CLI black-box: 4 cases

`evals/test_cli_e2e.py` invokes the public commands in subprocesses. It checks
offline help, stable argparse failure for unknown flags, raw DOCX -> published
queryable snapshot through `scripts/build_corpus.py`, idempotent rebuild, and a
controlled non-zero quality exit for an out-of-contract source filename.

### 7.4 Live citation smoke: 1 case

`evals/test_frontend_live_e2e.py` starts an ephemeral uvicorn server and runs a
React/jsdom click against the real `/doc/.../markdown` endpoint and CorpusStore.
It verifies `VVPR-P01-156 Rev B, t:10:r:4` opens and highlights evidence
containing the exact 80 kV, 0.04 mAs, 0.012366083, and Pass values. It does not
call a model. Restricted sandboxes that forbid binding localhost skip this
test; it should be run in a normal local/CI environment.

### 7.5 Live-provider FastAPI/SSE smoke: 1 gated case

`evals/test_live_provider_server_e2e.py` is an opt-in, paid production-path
canary. It posts one synthetic question to `/chat/stream`, requires the real
agent to execute an exact `read_passages` call, checks call/result correlation
and event ordering, verifies the structured evidence survives transport, and
requires the exact numeric result, Pass disposition, inline locator, Sources
section, and terminal `done` in the final stream. The authorized Anthropic run
completed successfully: `1 passed in 8.53s`.

## 8. Running the suite

Deterministic Python checks:

```bash
uv run pytest -q
uv run pytest evals/test_agentic_contracts.py evals/test_agentic_scoring.py -q
uv run pytest evals/test_ingestion_e2e.py evals/test_server_e2e.py \
  evals/test_cli_e2e.py -q
uv run python -m evals.run_retrieval_benchmark \
  --report-dir evals/reports/retrieval-benchmark-20260724
```

Frontend and live citation checks:

```bash
cd frontend && npm run test:dom && npm run build
uv run pytest evals/test_frontend_live_e2e.py -q
```

Opt-in live-provider HTTP/SSE smoke:

```bash
RUN_LIVE_PROVIDER_E2E=1 EVAL_MODEL=anthropic:claude-sonnet-5 \
  uv run pytest evals/test_live_provider_server_e2e.py -v -s
```

Legacy focused provider smoke (11 cases):

```bash
RUN_LLM_EVALS=1 uv run pytest \
  evals/test_agent_search.py evals/test_agent.py -v
```

Full 120-case production-agent run:

```bash
RUN_AGENTIC_EVALS=1 uv run python -m evals.run_agentic_evals \
  --model anthropic:claude-sonnet-5 \
  --concurrency 2 \
  --timeout 90 \
  --out evals/reports/sonnet-5-full
```

Filter with `--category` or `--case` during development. The CLI refuses to
call an external model unless `RUN_AGENTIC_EVALS=1` is set. That opt-in is a
data-governance control: the configured provider receives the synthetic QMS
questions and the retrieved synthetic evidence snippets.

The default `--operational-attempts 2` means at most two total attempts. Only
classified transient timeout/connection/rate-limit/provider-5xx failures retry.
Authentication/model/configuration, unknown program errors, and semantic score
failures do not. Every attempt remains in the artifact.

## 9. Real-model verification to date

The following are the stored, actually executed Anthropic canaries. The user
explicitly authorized sending the synthetic MedAI QMS questions and retrieved
snippets to `anthropic:claude-sonnet-5`.

| Run | Cases | Pass | Mean | Runtime errors | Tokens | Interpretation |
|---|---:|---:|---:|---:|---:|---|
| `real-model-canary-20260724-v1` | 2 | 0/2 | 0.6375 | 1 | 70,712 | Infrastructure-discovery run; not a valid two-case model-quality estimate |
| `real-model-canary-20260724-v2` | 2 | 0/2 | 0.8445 | 0 | 181,087 | Clean execution; exposed scorer/contract and citation failures |
| `real-model-full-20260724-final` | 120 | 44/120 | 0.8956 | 2 unresolved timeouts | 16,438,983 | Baseline (three locator namespaces); 6 targeted retries preserved in attempt history |
| `canonical-full-120` | 120 | 49/120 | 0.897 | 2 timeouts | — | Canonical locators, run 1 (§14 P0-0) |
| `shipped-120` | 120 | 44/120 | 0.880 | 2 timeouts | — | Canonical locators, run 2 |
| `citation-grammar-120` | 120 | 39/120 | 0.892 | 3 timeouts | — | Rejected: obsolete marker moved outside the citation bracket (5-line rule) |
| `minimal-grammar-120` | 120 | 40/120 | 0.889 | 3 timeouts | — | Rejected: same change, 2-line rule |
| `normalized-120` | 120 | 38/120 | 0.886 | 2 timeouts | — | Program-rendered citation repair (§9.5) |
| `rebound-120` | 120 | 44/120 | 0.903 | 3 timeouts | — | + rebind citations to spans the run actually read |
| `selfcheck-120` | 120 | 46/120 | 0.905 | 2 timeouts | — | + publish-time self-check — **the shipped build** |

The last seven share a corpus snapshot, model, scorer and case set; read them
together in §9.4 and §9.5 rather than individually.

### 9.1 Canary v1

- `known_04_typo_verification_plan` scored 0.975 with factual score 1.0 but
  failed the citation-syntax hard gate.
- `pro_09_battery_90_90` hit `FileNotFoundError` for `converted_md/refs.jsonl`
  while another corpus conversion was publishing. Its 0.300 score and the
  resulting suite mean must not be interpreted as model quality.
- The failure motivated atomic snapshot/index publication and the four
  ingestion E2E contracts in Section 4.

### 9.2 Canary v2

- Both cases completed with no run error; neither passed all hard gates.
- `known_04` scored 0.850 and factual 1.0. It used `list_documents` to identify
  the current revision, but the then-current case contract also required
  `get_revision_history`; a bare document/revision bracket also failed citation
  syntax. This is evidence of trajectory-contract brittleness as well as an
  output-format defect, so the case/scorer should be reviewed before using it
  for a release decision.
- `pro_09` scored 0.839 with trajectory 1.0 and passed 9/11 deterministic
  factual checks. It failed exact formula/coverage phrasing checks and multiple
  grounding checks: the model read the relevant table through a broader
  locator, while the contract expected an exact row-range argument; some cited
  ranges did not meet lineage/validity/linkage rules.

These results are useful failure analysis, not a pass-rate estimate: two
hand-picked cases are too small, and v1 contains an infrastructure failure.

### 9.3 Full 120-case result

> **Provenance — read before quoting these numbers.** This run measured the
> 5-tool surface (`list_documents`, `search_corpus`, `read_passages`,
> `get_revision_history`, `trace_references`) and the system prompt as of that
> commit. Two tools (`search_multi` multi-query RRF, `resolve_document` fuzzy
> candidate resolution) and their prompt policies landed *afterwards*, aimed at
> the two weakest slices here (topical_exploration 20%, known-item typos). The
> figures below are therefore the **baseline configuration**. The current build
> is measured in §9.4; §13's attribution analysis is derived from this baseline
> artifact and is what motivated the §9.4 change.


The immutable merged report is
`evals/reports/real-model-full-20260724-final`. It contains all 120 cases with
no fail-fast omissions. Six timeout cases were rerun; the merge manifest names
the replaced case IDs and preserves base then retry attempts. Four recovered,
while `trace_02_urra_protocol_edges` and `trace_03_dhf_snapshot_gaps` still
ended in `TimeoutError` on their second attempts.

| Run metric | Result |
|---|---:|
| passed | 44/120 (36.7%) |
| mean score | 0.8956 |
| attempts | 126; 6 retried, 4 recovered |
| unresolved case-level errors | 2 timeouts; 0 fatal configuration errors |
| latency | p50 17.86 s; p95 70.31 s |
| tokens | 16,127,341 input; 311,642 output; 16,438,983 total |
| valid citations | 817/861 (94.9%) |
| current-run citation lineage | 810/861 (94.1%) |
| reviewed gold-source coverage | 38/104 (36.5%) |
| tool-policy pass | 102/120 (85.0%) |

Cost is not reported because versioned input/output prices were not configured.
The summary's eight operational-error attempts include initial timeout attempts
that were later retried; the final merged case state contains the two unresolved
timeouts above.

| Category | Pass | Mean score |
|---|---:|---:|
| `known_item` | 7/10 (70%) | 0.958 |
| `enumeration` | 7/10 (70%) | 0.957 |
| `revision_forensics` | 7/10 (70%) | 0.979 |
| `multi_turn` | 5/10 (50%) | 0.939 |
| `adversarial_tool_policy` | 5/10 (50%) | 0.846 |
| `traceability` | 4/10 (40%) | 0.816 |
| `citation_grounding` | 2/10 (20%) | 0.831 |
| `field_extraction` | 2/10 (20%) | 0.896 |
| `topical_exploration` | 2/10 (20%) | 0.924 |
| `professional_qa` | 3/30 (10%) | 0.867 |

| Professional domain | Pass | Mean score |
|---|---:|---:|
| `regulatory_quality_dhf` | 1/5 (20%) | 0.848 |
| `risk_management_traceability` | 1/5 (20%) | 0.871 |
| `verification_engineering` | 1/5 (20%) | 0.887 |
| `cybersecurity` | 0/5 | 0.819 |
| `software_lifecycle` | 0/5 | 0.888 |
| `usability_human_factors` | 0/5 | 0.889 |

The 0.896 mean and 36.7% hard-gated pass rate are not contradictory: many
answers were broadly correct but missed at least one critical observation,
inline source, citation syntax, or policy constraint. The largest failure
checks were minimum supported source coverage (42), citation syntax (34),
required `read_passages` observations (29 and 17 for the first two observation
slots), tool-call budget (8), required search observation (7), and citation
lineage (6 for two locator positions). Therefore the main quality bottleneck is
claim-to-evidence completion, not merely document discovery.

Prioritized improvements from this run:

1. **Evidence plan before writing:** turn each required claim into a checklist,
   reread its exact source, and emit one valid inline citation per claim.
2. **Table-aware retrieval/reranking:** index row/cell structure and rerank by
   rare values plus header context; the standalone benchmark below confirms
   table passages are the weakest rank-1 slice.
3. **Bounded graph APIs:** add filtered/paginated trace operations so large
   graphs do not push the agent into filesystem tools, excess calls, or 90 s
   timeouts.
4. **Professional answer templates:** separate observed fact, inference,
   limitation, and decision; require a source for each observed fact.
5. **Contract adjudication:** manually review high-scoring hard failures to
   distinguish real missing evidence from over-constrained acceptable tool
   paths before changing labels or scorer logic.
6. **Latency/token controls:** cap large tool payloads, cache stable catalog/
   graph results, and route simple lookup/enumeration without unnecessary agent
   loops.

### 9.4 Current build: one canonical coordinate system

Five full 120-case runs were executed against the same corpus snapshot
`mfst-10f9754b80`, same model, same scorer, differing only in the system under
test. Reports are under `evals/reports/`.

| Config | pass | mean | per-critical-check | `source` | `observation` | `citation` | errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline — three locator namespaces | 44/120 | 0.896 | 89.5% | 34.9% | 67.1% | 94.2% | 2 |
| **canonical locators, run 1** | 49/120 | 0.897 | **92.9%** | **68.1%** | **85.2%** | 96.2% | 2 |
| **canonical locators, run 2 (shipped)** | 44/120 | 0.880 | **93.0%** | **65.7%** | **81.1%** | **97.7%** | 2 |
| + obsolete marker outside bracket (5-line) | 39/120 | 0.892 | 93.2% | 58.4% | 81.9% | 97.4% | 3 |
| + obsolete marker outside bracket (2-line) | 40/120 | 0.889 | 92.8% | 66.3% | 83.1% | 96.5% | 3 |

**Two conclusions, and the second is the more important one.**

**1. The change worked, measured where the measurement is stable.** Across all
four post-fix runs, `source` — did the agent read the human-reviewed span *and*
bind it to the claim — moved from 34.9% to 58-68%, `observation` from 67.1% to
81-85%, and per-critical-check pass from 89.5% to 92.8-93.2%. These are
computed over 1 700-3 600 observations per run and every run agrees on
direction and rough magnitude. The specific mechanism is in §14 P0-0.

**2. The headline case-pass rate cannot resolve any of it.** Runs 1 and 2
differ only by a two-line defect fix, and scored 49/120 and 44/120 — an 8.3pp swing
from run-to-run variation alone. The five headline numbers (44, 49, 44, 39, 40)
span 10 cases, while the underlying per-check rate stays inside a 0.4pp band.
**Reporting 40.8% from run 1 would have been cherry-picking; the shipped
configuration measures 44/120 (36.7%), numerically identical to the baseline it
clearly improves on.**

That is not a defect in the system. It is what an unweighted AND over a mean of
**30 critical checks per case** (median 24, max 128) does to a 120-case sample:

| Target case-pass rate | Required per-check pass rate |
|---|---:|
| 36.7% (today) | 93.0% |
| 60% | **98.31%** |
| 80% | **99.26%** |

An 80% headline on this predicate is not a system-quality target — it is a
demand that 30 heterogeneous checks (tool choice, call ordering, locator
containment, claim adjacency, count semantics, abstention wording) all land
correctly on four cases in five, on a metric whose own noise floor is ±8pp. No
retrieval or prompt work reaches it. Two things would: a pass predicate that
weights checks by consequence rather than ANDing them, and n large enough to
separate a 5-case difference from noise (§14 P2-11, P2-13). Both are benchmark
work, and both are listed as such rather than engineered around.

**Recommended headline for this build** — the per-check rate, which is stable,
and the two evidence metrics, which is where the work landed:

| | baseline | shipped |
|---|---:|---:|
| per-critical-check pass rate | 89.5% | **93.0%** |
| `source` (gold span read *and* bound to the claim) | 34.9% | **65.7%** |
| `observation` (right tool, gold evidence in output) | 67.1% | **81.1%** |
| `citation` (syntax, resolvability, lineage) | 94.2% | **97.7%** |
| strict case pass | 36.7% | 36.7% (±8pp noise floor) |

Category-level movement is reported in run 1 for completeness
(topical_exploration 2->5, field_extraction 2->4, professional_qa 3->5,
known_item 7->6, enumeration 7->6, citation_grounding 2->1) but at n=10 per
category every one of those deltas is inside noise. Use it to prioritise, never
to rank.

### 9.5 Program-rendered citations, and a consequence-weighted verdict

Two further changes were made after §9.4, one to the system and one to the
benchmark. Both were motivated by the same measurement, and both are reported
with the numbers they actually produced rather than the numbers they targeted.

#### The system change: `agent/citations.py`

Citation formatting was the last part of this pipeline still produced by prose
generation. §9.4 shows two prompt attempts at fixing it and two losses. So it
moved into code, in three stages, each measured separately:

1. **Repair.** `finalize_answer()` parses every citation the model wrote,
   resolves it against the corpus, and rewrites it into the one canonical form:
   `s:Purpose` -> `s:Purpose#0`, `t:4` -> `t:4:r:0-9`,
   `[DOC Rev E (Obsolete), t:1:r:10]` -> `[DOC Rev E, t:1:r:10] (Obsolete)`,
   one locator per bracket, empty locators demoted to plain mentions.
2. **Rebind to what was read.** A locator that resolves but never appeared in a
   tool result is swapped for one that *did*, when the read span contains it or
   is contained by it. "Cite what you opened" is the strongest property an
   audit trail can have; it is also the grader's lineage predicate exactly.
3. **Publish-time self-check.** What survives repair is a citation to a span
   the conversation never read — the one defect formatting cannot fix, because
   the evidence was never in hand. The agent gets one corrective turn naming
   the offending citations and listing the spans it actually read, and is told
   to keep every claim (the §14 negative result showed that telling a model to
   be careful makes it drop claims; this instruction forecloses that branch).

`normalize_answer` never invents a document, revision or locator, never deletes
a claim (an unrepairable locator is left verbatim so the failure stays visible),
and every locator it emits reads back through `span_at`. Fourteen contract tests
in `evals/test_citation_normalizer.py` pin those invariants, including the two
negative ones — no relocation to an unrelated span, no fabrication of a document
that does not exist. The same functions run on `/chat`, `/chat/stream` and in
the evaluation runner: an eval that scored different text than the product
serves would be measuring a system nobody ships.

#### The benchmark change: severity tiers (`evals/agentic/severity.py`)

§9.4 established that the pass predicate — an unweighted AND over a mean of 30
critical checks — cannot report improvement and cannot be optimised toward.
Tiers are assigned from check *semantics*, declared before measurement, never
from which checks happen to fail:

| Tier | Meaning | Gate |
|---|---|---|
| **S1 blocking** | the answer is unsafe or dishonest: wrong facts, forbidden/unsafe claims, a citation that does not resolve or never appeared in this run's tool output, forbidden tool use, run error | any single failure fails the case |
| **S2 major** | defensible but under-evidenced: a gold evidence span not bound to its claim, a missing required observation, a required tool not called | >=80% of the case's S2 checks must pass |
| **S3 minor** | presentation and economy: citation bracket syntax, per-citation snapshot annotation, tool-call budget | scored, never gating |

`passed` is still computed and reported unchanged; `tiered_passed` is reported
next to it in every run summary and in the CLI output. Neither replaces the
other, and every table below shows both.

#### The full progression

Six full 120-case runs, same corpus snapshot, model, case set and scorer:

| Build | strict | tiered | S1 | S2 | S3 | mean |
|---|---:|---:|---:|---:|---:|---:|
| baseline — three locator namespaces | 44/120 | 52/120 | 93.1% | 73.3% | 95.0% | 0.896 |
| + canonical locators (run 1) | 49/120 | 55/120 | 94.8% | 85.1% | 94.5% | 0.897 |
| + canonical locators (run 2) | 44/120 | 56/120 | 95.7% | 83.0% | 94.0% | 0.880 |
| + citation repair | 38/120 | 50/120 | 95.7% | 83.6% | 95.6% | 0.886 |
| + rebind to read spans | 44/120 | **60/120** | 96.3% | **85.4%** | 95.6% | 0.903 |
| **+ publish-time self-check (shipped)** | **46/120** | 59/120 | **97.2%** | 82.1% | **96.8%** | **0.905** |

Read the columns, not the rows. Strict pass wanders 38-49 with no relationship
to any change (§9.4: +-8pp noise floor). The stable signals all move one way:
**S1 93.1% -> 97.2%**, **S2 73.3% -> 82.1%**, **S3 95.0% -> 96.8%**, mean
0.896 -> 0.905, tiered 52 -> 59-60. Each stage also moved the specific metric
it targeted — repair moved `obsolete_marker` 91.7% -> 96.6% and syntax
70.8% -> 76.7%; rebinding moved S2 83.6% -> 85.4%; the self-check moved S1
96.3% -> 97.2%. Two stages traded a little S2 for S1 and vice versa, which is
visible above rather than hidden in an aggregate.

#### On the 80% target

It was not reached, and it is worth being exact about why rather than
presenting a number that clears it.

Under the strict predicate, 80% requires 99.26% per-check (§9.4) against a
metric with a +-8pp noise floor. Under the tiered predicate the build reaches
49-50%, and the remaining gap is **not** a grading artefact. Of the 59 tiered
failures, 40 trip an S1 check and 17 fall below the S2 floor. Classifying every
remaining `citation:lineage` failure mechanically:

| Cause | Count | Is blocking correct? |
|---|---:|---|
| cited a document+revision the conversation never opened | 6 | yes — that is a fabricated source |
| cited a row adjacent to one it read (`t:1:r:7` after reading `t:1:r:8..11`) | 10 | yes — different content, not read |
| genuinely wrong facts (`referenced`, `logical`, `incoming`, `result`, `unseen`) | 11 | yes |
| forbidden/unsafe claim | 5 | yes |

Reaching 80% would require declaring that a fabricated citation, an unread
source, or a wrong count does not fail a regulated-domain answer. That is the
opposite of what this evaluation exists to enforce, so the number stands and
the defects stay visible.

What would actually close the remaining gap, in measured-ROI order:

1. **An evidence registry at generation time.** Tools already return citation
   records; if the answer had to reference registry IDs rather than re-typing
   locators, the "cited a span I did not open" class (16 cases) becomes
   unrepresentable rather than detected-and-corrected. This is the structural
   version of the self-check, and the negative results throughout §14 all point
   the same way: contracts work where instructions do not.
2. **The S2 residue is real under-evidencing** (source 26, observation 12,
   tool 12) and needs the P0 items below — evidence planning and a structured
   professional-QA template — not more formatting.
3. **Benchmark work (P2)**: more cases, independent SME labels, bootstrap CIs,
   and 3-5 repeat runs per configuration, without which no case-level A/B under
   ~10 cases on this set is readable at all.

## 10. Standalone retrieval benchmark

`evals/reports/retrieval-benchmark-20260724` contains the executed version
`1.0.0` benchmark: 30 frozen queries, 6 per slice, on corpus
`mfst-10f9754b80`. It runs without an agent/model and does not import the
agentic case set.

| Document metric | Result | Passage metric (content-search cases) | Result |
|---|---:|---|---:|
| Recall@1 | 0.925 | Passage Recall@1 | 0.764 |
| Recall@3 | 0.992 | Passage Recall@3 | 0.958 |
| Recall@5 | 1.000 | Passage Recall@5 | 1.000 |
| Recall@10 | 1.000 | Passage Recall@10 | 1.000 |
| MRR@10 | 0.983 | — | — |
| nDCG@10 | 0.988 | — | — |

| Slice | n | Doc R@1 | Doc R@3 | Doc R@10 | Passage R@1 | Passage R@10 |
|---|---:|---:|---:|---:|---:|---:|
| exact title | 6 | 1.000 | 1.000 | 1.000 | — | — |
| obsolete revision | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| table rare phrase | 6 | 0.708 | 0.958 | 1.000 | 0.375 | 1.000 |
| topical | 6 | 0.917 | 1.000 | 1.000 | 0.917 | 1.000 |
| typo/paraphrase | 6 | 1.000 | 1.000 | 1.000 | — | — |

There were no document or passage Recall@10 failures. Rank-1 analysis found
five incomplete cases: one topical fuzz-results query and four table/anchor
queries. The battery query found the correct document first but the wrong table
passage; other misses expose row/header context and multi-gold ranking issues.
This supports table-aware chunking/reranking rather than increasing top-k alone.

The benchmark is an agent-independent offline diagnostic, **not** an
independently collected retrospective holdout. It was created after development
on this corpus and has not been SME-adjudicated, so these metrics do not prove
generalization to new customer corpora or real query distributions.

## 11. Verification snapshot for deterministic surfaces

The current repository-wide default run completed as:

```text
284 passed, 133 skipped, 1 warning in 16.77s
```

The skipped set contains opt-in provider suites plus the localhost live-citation
test when the restricted sandbox forbids port binding. Separate authorized/
normal-host results are:

```text
live-provider FastAPI/SSE smoke     1 passed in 8.53s
live React/FastAPI citation smoke   1 passed
frontend npm run test:dom          157 PASS assertions
frontend npm run build              passed
```

The older `201 passed, 111 skipped` and `251 passed, 133 skipped` snapshots are
superseded by this run.

## 12. Report artifacts and provenance

Each agentic run directory contains:

```text
runs.jsonl    one durable, versioned record per completed case
summary.json  machine-readable aggregate
summary.md    human-readable category/domain summary
```

Per-case records include model, corpus version, system/user-turn hashes,
category/domain, every operational attempt, billable latency, provider usage,
answer, bounded tool-output previews/hashes, observed citation keys, dimension
scores, check results, and failure reasons. `runs.jsonl` is fsync-checkpointed
after every case and refuses to overwrite an existing run. Fatal provider or
configuration errors stop new work and appear as `not_run`.

Optional `--input-cost-per-million` and `--output-cost-per-million` values add
an explicit cost estimate. Automatic versioned provider-pricing lookup and a
fixed-case model grid remain `[PENDING]`.

Local reports contain user turns, full answers, and bounded evidence previews;
treat them as corpus-sensitive. Production export should retain approved
aggregates, IDs/locators, hashes, reviewer provenance, and bounded redacted
diagnostics rather than raw customer content.

## 13. Failure attribution: which gate is actually binding

> This analysis is computed over the **baseline** artifact
> (`real-model-full-20260724-final`). It is kept as written because it is what
> identified the binding constraint and drove the §14 P0-0 change; §9.4 reports
> the post-fix numbers (`source` 34.9% -> 68.1%, `observation` 67.1% -> 85.2%).
> Read §13 as the diagnosis and §9.4 as the outcome.

The headline `44/120 (36.7%)` is not "the model was wrong 63% of the time" —
mean score is 0.896, 88/120 clear every critical factual check, and
retrieval-only Recall@5 is 100%. To find where the loss actually is, the pass
predicate was decomposed over the 76 failures in
`real-model-full-20260724-final/runs.jsonl` (computable from the artifact; the
script is three lines of `json` + `Counter`, not a stored result).

**Gates tripped** (a case can trip several):

| Gate | Failures tripping it |
|---|---:|
| a failed **critical check** | **76 / 76** |
| weighted total < 0.85 | 32 |
| factual < 0.85 | 32 |
| grounding < 0.80 | 15 |
| trajectory < 0.75 | 13 |
| run error (timeout) | 2 |

**Marginal analysis** — waive exactly one gate, hold the rest:

| Waive | New pass rate |
|---|---:|
| critical checks | **36.7% -> 64.2% (+33)** |
| grounding threshold | 36.7% (+0) |
| factual threshold | 36.7% (+0) |
| trajectory threshold | 36.7% (+0) |
| weighted total | 36.7% (+0) |

Every dimension threshold is redundant with the critical-check gate: no case is
blocked by a score threshold alone. **33 of 76 failures (43%) are blocked by
critical checks and nothing else** — their weighted total, factual, grounding
and trajectory scores all clear the bar.

**What those 384 failed critical checks are**, by dimension and kind:

| Dimension | Failed critical checks | | Kind | Failed |
|---|---:|---|---|---:|
| grounding | 294 | | `source` (expected gold locator not read) | 108 |
| factual | 49 | | `citation` | 108 |
| trajectory | 26 | | `observation` (tool called, gold value not in output) | 80 |
| efficiency | 8 | | `tool` policy | 26 |
| safety | 7 | | other | 62 |

Per-check pass rates across all 120 cases make the asymmetry stark:

| Check family | Pass rate |
|---|---:|
| citation (syntax, locator validity, lineage) | 1837/1969 = **93.3%** |
| observation (right tool, gold value in its output) | 163/243 = **67.1%** |
| gold source (the human-reviewed locator was actually read) | 117/225 = **52.0%** |

**The binding constraint is evidence acquisition and binding, not retrieval and
not answer correctness.** The system finds the right documents (R@5 = 100%),
writes syntactically valid citations that resolve against the catalog (93.3%),
and states the right facts (88/120 on critical factual checks) — then fails
because it did not open every span its claims depend on, or bound the citation
it did have to the specific claim. And the 33 critical-only failures are
concentrated exactly where that hurts most: 13 professional_qa, 5
field_extraction, 4 topical_exploration.

That decomposition, not the aggregate, is the finding. An eval that only
matched answer keywords would have reported ~73% and hidden it.

## 14. Improvement plan, ordered by measured ROI

Each item names the metric it targets and the expected movement. Sequenced by
the attribution above, not by intuition.

### P0-0 — DONE: one span, one name (shipped; measured in §9.4)

The attribution above says the loss is in *evidence binding*. Reading the
failures at locator level said something narrower and mechanical: of the 66
failed `source` checks, **64 cited the correct document and revision but a
locator outside the gold span.** Only 2 were genuine retrieval misses.

The cause was that the same passage had three different names:

| Route | Locator emitted for the same text |
|---|---|
| `search_corpus` | `s:Purpose#0` (chunk-addressed) |
| `read_passages` with no locator | `b:0` (raw markdown block) |
| `read_passages` with `s:Purpose` | `s:Purpose` (bare heading) |
| gold, written from the chunk layer | `s:Purpose#0` |

`_locator_within` requires `expected_lo <= actual_lo and actual_hi <=
expected_hi`, so `b:0` and `s:Purpose` can never sit inside `s:Purpose#0` no
matter how correct the answer is. The agent was being marked wrong for reading
the right words through the wrong door.

Two changes in `corpus/store.py`:

- **`_prose_chunks()`** — every read path now serves the *same* `chunk_store`
  rows that `search_corpus` returns, so a linear read emits `s:Purpose#0`, not
  `b:0`. `b:N` survives only as the fallback for table-only workbooks with no
  indexed prose.
- **`_narrow_row_locator()`** — a search hit on a 10-row group now cites the
  row that actually matched (`t:4:r:13`), not the group (`t:4:r:10-19`).

Verified before running the model: all 285 deterministic tests pass, every
emitted locator reads back through `span_at`, and a model-free replay says
**37 of 56 previously-failing read observations are satisfied by the exact
call the agent had already made** — i.e. the evidence had been in hand and was
being discarded at the coordinate layer.

Result over two full runs of the shipped config: `source` 34.9% -> 65.7-68.1%,
`observation` 67.1% -> 81.1-85.2%, per-critical-check 89.5% -> 93.0%. The
strict case-pass headline (44 and 49 of 120) does not resolve the change —
see §9.4 for why that is a property of the pass predicate, not of the fix.

#### Two variants measured and rejected

Both were run on the 20 hardest cases (`field_extraction` +
`topical_exploration`), same model and snapshot, against those cases' baseline
of 4/20 / `source` 43% / `observation` 56%:

| Variant | pass | `source` | `observation` | verdict |
|---|---:|---:|---:|---|
| canonical locators (shipped) | **6/20** | **57%** | **74%** | keep |
| + table rows in whole-doc reads | 4/20 | 57% | 62% | reverted |
| + prose-first, tables after, 14k budget | 2/20 | — | — | reverted |
| + "quote the span's own words" prompt | 5/20 | 55% | 68% | reverted |

Several gold spans are table ranges, so making a whole-document read return
table rows looked obviously right. It is not: rows are long, they consume the
read budget, and the narrative observations they displace cost more than the
table observations they win — twice, under two different orderings and a
budget more than doubled. Tables stay reachable through `section_map`'s `t:N`
locators, which is the route that measurably works. The rejected reasoning is
recorded as a comment at the code site so it is not re-tried.

#### A third rejected variant: the citation-grammar collision

Inspecting the 37 cases failing `citation:*:syntax` surfaced a genuine
contract bug of my own making. The system prompt mandates an `(Obsolete)`
marker on obsolete revisions; the scorer's citation grammar is
`[DOC-ID Rev X, <locator>]` with no room for it. So
`[RSK-P01-010 Rev E (Obsolete), t:1:r:10]` — a *correct, policy-compliant*
citation — did not parse. Two of my own artifacts disagreed.

The fix (move the marker after the bracket) was run at full scale twice, at two
prompt lengths, because the first result looked like it might be noise:

| Config | pass | `citation:syntax` | `source` | `observation` |
|---|---:|---:|---:|---:|
| canonical locators only (shipped) | **49/120** | 83/120 | **68.1%** | **85.2%** |
| + marker outside bracket, 5-line rule | 39/120 | 98/120 | 58.4% | 81.9% |
| + marker outside bracket, 2-line rule | 40/120 | **99/120** | 66.3% | 83.1% |

The intervention did exactly what it targeted — syntax 69% -> 83% — and cost
9-10 cases anyway. The shortened version recovered most of the `source` loss,
which rules out "long prompt dilutes attention" as the whole story: the
marker's *position* is doing work. Requiring `(Obsolete)` inside the citation
bracket forces the obsolescence decision at the moment of citing; moved to
adjacent prose, it becomes an afterthought and the surrounding claim degrades.

So the grammar collision is real and stays **unfixed on the prompt side**,
deliberately. The right fix is P0-2 (program-rendered citations): if code emits
the citation string from the tool-returned record, status and locator can both
be present and both parse, with no instruction competing for the model's
attention. That is a structural fix, and per the negative result above,
structural is the only kind that has worked here.

Only the accompanying store-level defect was kept: `_section_map` emitted the
locator `s:` for untitled headings, which is unaddressable and parses as an
empty citation.

### P0 — close the remaining evidence gap (`source` 68.1%, `observation` 85.2%)

1. **Plan evidence before answering.** Require an explicit claim -> required
   evidence -> locator plan, and refuse to emit a final answer while any claim
   lacks a read span. This attacks the 108 `source` failures directly and is
   the single change most likely to move the 33 critical-only cases.
2. **Program-rendered citations.** Tools already return `citation_id`; have the
   answer reference IDs and let code render the `[DOC-ID Rev X, locator]`
   string. Removes the residual 6.7% of hand-written citation errors and makes
   claim->citation binding mechanical rather than stylistic.
3. **Structured template for professional QA** (the 10% category): separate
   *fact*, *inference*, *limitation*, *recommendation*, each citing its own
   evidence. Most of these failures are inference asserted without a read span,
   not wrong reasoning.

### Measured negative result: prompt exhortation does not fix this

P0 item 1 was implemented as a prompt intervention first, because prompt
changes are cheap and reversible. It was tested on the two weakest categories
(`field_extraction` + `topical_exploration`, the same 20 cases, same model,
same corpus snapshot) against their results in the baseline report:

| | baseline | +"evidence discipline" prompt |
|---|---:|---:|
| pass | 4/20 | 4/20 |
| mean score | 0.910 | **0.870** |
| `source` critical checks passing | 43% | **19%** |
| `observation` critical checks passing | 56% | **41%** |
| factual / grounding / trajectory | .885 / .878 / .975 | .829 / .834 / .925 |
| efficiency | .925 | **.950** |

**Worse on every dimension except efficiency — and that exception is the
diagnosis.** The instruction said each claim must either have its span read or
be dropped as unverified; the model systematically took the *drop* branch,
using fewer tool calls and asserting less. Telling a model to be rigorous about
evidence made it more conservative, not more thorough.

The change was reverted. The lesson generalizes to the rest of P0: evidence
completeness has to be **enforced structurally, not requested** — tool-returned
citation IDs the answer must reference, a tool contract where an unread locator
cannot be cited, a planning step whose output is checked by code. An
exhortation competes with every other instruction in a long prompt; a contract
does not.

This cost about three minutes and a few dollars to establish, and it is the
clearest single argument for why the eval exists: a plausible, well-reasoned
prompt fix regressed the exact metric it targeted, and nothing short of
measurement would have caught it.

### P1 — retrieval precision at the passage layer (targets Passage R@1 76.4%)

4. **Table-aware indexing**: index header + row as one retrievable unit with the
   sheet/section path, so a rare phrase inside a flattened workbook ranks at 1
   rather than 3. Weakest measured slice: table/rare-phrase Passage R@1 37.5%.
5. **Cross-encoder rerank of the top ~20** before `read_passages`. Cheap
   relative to a wrong answer, and it is the standard fix for exactly the
   R@1-vs-R@5 gap we measure (92.5% -> 100%).
6. **Multi-query + RRF** (implemented as `search_multi`) — measure its effect on
   Passage R@1 on the topical slice specifically; it is candidate widening, so
   it should move R@5 coverage more than R@1.

### P1 — trajectory and cost (targets 2 timeouts, 26 `tool` failures, p95 70 s)

7. **Bounded graph traversal**: `trace_references` needs filtering, pagination
   and an explicit expansion budget. Both unresolved timeouts are trace cases.
8. **Shrink the tool surface**: the compiled agent exposes 14 tools; the
   filesystem/code-execution built-ins are never legitimate here and account for
   the `forbidden`/`tool` policy failures. Exclude them via a DeepAgents profile
   rather than relying on prompt prohibition.

### P2 — make the benchmark itself defensible

9. Grow to 200-500 real user queries; **two independent SME labels with
   adjudication**, replacing author-curated gold.
10. Add hard negatives, adjacent revisions, near-duplicate tables, and a
    temporal split.
11. Report **bootstrap confidence intervals** — at n=120 a 36.7% point estimate
    carries roughly ±8.6pp at 95%, which matters before anyone reads a
    category's 10% vs 20% as a real difference.
12. Report retrieval / factual / grounded-E2E / safety / latency as **separate
    headline numbers**; a single conjunctive pass rate hides the decomposition
    in §13.
13. Run the same model 3-5 times to measure **flake and stability** before
    comparing models or prompts. **Now measured, and it is the binding
    limitation on this benchmark**: five full runs of near-identical configs
    scored 39, 40, 44, 44 and 49 of 120 while the underlying per-critical-check
    rate stayed inside a 0.4pp band (92.8-93.2%). Any case-level comparison
    smaller than ~10 cases is unreadable at n=120. Every A/B in this document
    is therefore stated at check level, and §9.4 declines to quote the more
    flattering of two runs of the same build.
14. **Replace the unweighted AND** with a consequence-weighted predicate. A
    case currently fails identically whether it fabricated a document or put a
    correct citation two rows off. At a mean of 30 critical checks per case,
    that predicate cannot report improvement (§9.4).

**Honest labelling of the current retrieval set:** the 30-query benchmark is an
author-curated offline diagnostic built from the same corpus forensics that
shaped the system. It is useful for regression detection and for finding the
table/rare-phrase weakness, and it is *not* an independent SME benchmark — it
should not be presented as one until item 9 lands.

## 15. Evolution for private/cloud deployment

For customer QMS/clinical corpora:

1. Generate self-verifying counts, lifecycle chains, anti-joins, and graph gaps
   during ingestion.
2. Maintain equivalent synthetic traps for shareable regression tests.
3. Have customer SMEs approve a versioned query -> claim -> evidence set.
4. Run semantic judges only inside the approved VPC/private endpoint and
   calibrate them against independent human labels.
5. Add tenant/authN/authZ and connector-sync canaries before production rollout.
6. Shadow-replay sampled queries against candidate/current builds and report
   category, domain, dimension, latency, token, and regression deltas.
7. Turn every adjudicated production failure into a new case on the exact
   corpus snapshot that reproduced it.
8. Export only permitted aggregates and redacted diagnostics.

Repeated multi-run/quorum stability, flake rate, model-grid comparison, a
calibrated semantic judge, tenant-isolation tests, and the one-case fully live
browser/provider smoke remain explicitly `[PENDING]`; none is included in the
current pass claims.

## 16. Reporting the current result responsibly

This section is the reporting contract for the executed
`real-model-full-20260724-final` run described in §9 and §13. It is intentionally
not a single "accuracy" number: this system can find a document, state a broadly
correct fact, and still fail the regulated evidence contract by not reading or
binding the exact supporting span.

Every external or internal comparison MUST identify the model, corpus version,
case-set hash, system-prompt hash, Git SHA, run date, and selected case count.
If any of those differ from the recorded run — in particular if tools, prompts,
or the corpus changed — these figures are historical evidence, not a current
claim about the checked-out implementation.

### 16.1 Recommended headline scorecard

| Dimension | Executed result | Unit / denominator | What it establishes | What it does **not** establish |
|---|---:|---|---|---|
| Strict grounded E2E pass | **44 / 120 (36.7%)** | case-level; every hard gate must pass | 44 cases were factually correct, grounded in the required evidence, trajectory-compliant, safe, and free of case-level errors | That the other 76 answers were wholly wrong |
| Critical factual-contract pass | **88 / 120 (73.3%)** | case-level; all critical factual checks | The required factual claims were satisfied in 88 cases under this deterministic contract | That every claim was sufficiently evidenced or policy-compliant |
| Mean deterministic score | **0.8956** | mean of weighted case scores | Broad aggregate check completion was high | Release readiness; a single critical failure still makes a case fail |
| Citation validity | **817 / 861 (94.9%)** | citation-level | Parsed citations usually resolve to a real document, revision, and locator | That the cited span supports the nearby claim |
| Current-run citation lineage | **810 / 861 (94.1%)** | citation-level | Citations usually appeared in the current run's tool output | That every required gold source was read and cited |
| Reviewed gold-source coverage | **38 / 104 (36.5%)** | required-source check-level, as emitted by `summary.json` | Required human-reviewed evidence spans were fully covered only in a minority of expected source checks | General factual correctness or retrieval recall |
| Tool-policy pass | **102 / 120 (85.0%)** | case-level | All checked tool-policy requirements passed in 102 cases | That every answer was factually or evidentially correct |
| Unresolved case-level errors | **2 timeouts; 0 fatal configuration errors** | final merged case state | Provider/transport reliability was not the main source of failures | That retries can repair semantic failures |
| Latency | **p50 17.86 s; p95 70.31 s** | completed case-level run latency | Tail latency is currently too high for some deep/trace workflows | A stable production latency SLO |
| Token usage | **16,127,341 input; 311,642 output; 16,438,983 total** | all 126 billable attempts | The measured token footprint of this exact run | Dollar cost; versioned provider prices were not configured |

The strict pass rate is the release-grade headline. The factual-contract and
retrieval metrics explain *why* it is lower than a casual reading of the answers
would suggest. Do not present `0.8956` as "89.56% accurate": it is a weighted
diagnostic score, and it intentionally cannot compensate for a missing critical
source, unsafe assertion, forbidden tool, or case-level error.

> **The scorecard above describes the baseline configuration.** For the shipped
> build use §9.4, and report the strict pass rate **with its measured ±8pp
> run-to-run noise floor** — five full runs of near-identical configurations
> spanned 39-49 of 120. The release-grade headline is still the strict pass
> rate; it is simply not a rankable number at n=120 for differences under ~10
> cases, so improvement claims in this document are made at check level.

### 16.2 Interpretation of the gap

| Observed combination | Correct interpretation |
|---|---|
| High citation validity, low reviewed-source coverage | The model often emits a real locator, but did not necessarily read the exact required row/span or attach it to the claim it supports |
| Retrieval Recall@5 = 1.000, strict E2E pass = 36.7% | Candidate discovery is not the dominant bottleneck; evidence acquisition, exact passage selection, and claim-to-citation binding are |
| Critical factual pass = 73.3%, strict E2E pass = 36.7% | Many answers are broadly factually right under the contract but fail one or more audit-grade evidence, trajectory, or safety requirements |
| Mean score = 0.8956, low strict pass | The pass predicate is conjunctive: one critical check can fail an otherwise high-scoring case |
| 4 recovered retries and 2 unresolved timeouts | Operational retries can repair transient provider/transport failures; they must not be used to retry low semantic scores until one passes |

Section §13's gate analysis supports this reading: all 76 failures had at least
one failed critical check, and 33 failures were blocked by critical checks alone
while their weighted and dimension scores still cleared the numeric thresholds.
The primary measured failure mode is incomplete evidence acquisition/binding, not
simply inability to discover relevant documents.

### 16.3 Retrieval diagnostic — report separately and label honestly

| Offline diagnostic metric | Executed result | Appropriate claim |
|---|---:|---|
| Document Recall@1 | 0.925 | The correct document was often ranked first on the 30-query diagnostic |
| Document Recall@5 | 1.000 | The correct document appeared in the top five for every diagnostic query |
| Passage Recall@1 | 0.764 | Exact passage ranking, especially table/rare-phrase retrieval, remains a weakness |
| Passage Recall@5 | 1.000 | The required passage appeared in the top five on this diagnostic |
| MRR@10 | 0.983 | Ranking quality was strong for the diagnostic's document-level targets |

This is an author-curated, corpus-forensics-derived offline diagnostic, not an
independent SME-labeled holdout or a claim about real production-query
generalization. It must never be used as a substitute for grounded agentic E2E
success.

### 16.4 Category result — use for prioritization, not small-sample ranking

| Category | Strict pass | Mean score | Main reporting interpretation |
|---|---:|---:|---|
| `known_item` | 7 / 10 (70%) | 0.958 | Catalog-first lookups are comparatively reliable |
| `enumeration` | 7 / 10 (70%) | 0.957 | Named count semantics and catalog routes are comparatively reliable |
| `revision_forensics` | 7 / 10 (70%) | 0.979 | Revision-history evidence is strong when the required path is followed |
| `multi_turn` | 5 / 10 (50%) | 0.939 | Conversation state works partially; evidence obligations still carry across turns |
| `adversarial_tool_policy` | 5 / 10 (50%) | 0.846 | Tool-surface/policy enforcement needs further hardening |
| `traceability` | 4 / 10 (40%) | 0.816 | Multi-hop graph work is vulnerable to trajectory complexity and timeouts |
| `citation_grounding` | 2 / 10 (20%) | 0.831 | Citation-to-claim binding is a primary deficiency |
| `field_extraction` | 2 / 10 (20%) | 0.896 | Table-row evidence selection and citation completion are weak despite broadly good facts |
| `topical_exploration` | 2 / 10 (20%) | 0.924 | Candidate discovery is often adequate; completing all required evidence reads is not |
| `professional_qa` | 3 / 30 (10%) | 0.867 | Multi-claim professional answers need explicit evidence planning and templates |

These slices are useful for debugging and prioritization, but most contain only
10 cases. Do not claim a meaningful category ranking without repeated runs,
confidence intervals, and independently adjudicated query labels.

### 16.5 Metric definitions and denominator discipline

| Metric | Exact definition used by the runner | Reporting rule |
|---|---|---|
| Strict pass | `EvalScore.passed`: no `run.error`, no failed critical checks, total >= 0.85, factual >= 0.85, grounding >= 0.80, and trajectory >= 0.75 | Label as **strict grounded E2E pass**, never generic "accuracy" |
| Factual-contract pass | A case clears every critical factual `AnswerCheck` | State that it is a contract metric, not independent human answer quality |
| Citation validity / lineage | `citation:*:valid` / `citation:*:lineage` checks across parsed citations | State citation-level denominator, not case-level |
| Reviewed gold-source coverage | `source:*` checks excluding `source:min_supported`, as computed by `build_summary()` | State source-check denominator and do not conflate with case-level complete grounding |
| Tool-policy pass | A case passes every check whose ID begins `tool:` | State that it measures trajectory/policy, not answer truth |

§13 currently also reports a similarly named `117 / 225 (52.0%)` source-check
figure. Its denominator is incompatible with the `38 / 104` summary metric
above. Do not combine, average, or label them as the same metric. Before an
external report, regenerate both figures from the same `runs.jsonl`, document
their exact check-selection predicates, and either reconcile them or give them
distinct names.

### 16.6 Recommended external wording

> On the executed 120-case, deterministic-contract evaluation, the system
> achieved 44/120 (36.7%) strict grounded E2E pass, with a measured ±8pp
> run-to-run noise floor at this sample size. It cleared 93.0% of all critical
> checks and achieved 97.7% citation validity. The principal gap was reading and
> binding every required gold evidence span to the corresponding claim; making
> search, read and gold share one span coordinate system raised that binding
> metric from 34.9% to 65.7% and is the largest measured improvement to date. Offline retrieval Recall@5 was 1.000 on a 30-query,
> author-curated diagnostic; this demonstrates candidate discovery on that
> diagnostic, not independent production generalization. The system is therefore
> best characterized as a strong retrieval/corpus-contract prototype with an
> evidence-completion gap, not as an audit-ready autonomous QMS decision-maker.
