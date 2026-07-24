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
| `real-model-full-20260724-final` | 120 | 44/120 | 0.8956 | 2 unresolved timeouts | 16,438,983 | Final merged full-set result; 6 targeted retries preserved in attempt history |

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
> figures below are therefore a **baseline for the previous configuration**, not
> a measurement of the current build; the re-run is pending. Every number in
> §13's attribution analysis is derived from this same artifact and carries the
> same caveat.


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

### P0 — close the evidence gap (targets `source` 52% and `observation` 67%)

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
    comparing models or prompts.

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
