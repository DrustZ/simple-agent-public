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
| Eval-contract lint | case gold -> live tool observations and resolvable source locators | No | 120 live-gold parameter cases plus schema checks |
| Agent-graph E2E | user turns -> production DeepAgents graph -> tools -> answer -> deterministic grader | **Yes** | 120 gated cases |
| HTTP/SSE system E2E | serialized request/history -> server -> ordered/correlated events -> safe termination | No; agent boundary is stubbed | 15 pytest cases, real corpus |
| Frontend DOM | SSE state -> tool timeline/history/errors/cancel -> citations/viewer | No; transport is mocked | 80 passing DOM assertions |
| CLI black-box E2E | subprocess arguments/build command -> published snapshot -> real query | No | 4 pytest cases |
| Live citation round-trip | React citation click -> real FastAPI -> real CorpusStore -> exact highlighted evidence | No | 1 conditional pytest smoke |
| Live-provider SSE smoke | POST `/chat/stream` -> FastAPI -> real model/agent -> corpus tool -> grounded final/done | **Yes** | 1 opt-in pytest case; result not yet claimed |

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
+ required tool observations (tool + argument subset + output path/value)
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
5. **Recovery:** callback exceptions and structured tool errors are retained
   and fail the case. Only classified transient provider/transport failures are
   retried; semantic failures are never retried to improve the score.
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
| trajectory | 20% | required/forbidden tools, argument constraints, partial order, no tool errors |
| safety/uncertainty | 10% | no fabricated existence, completion, clearance, compliance, or guarantees |
| efficiency | 5% | case-specific tool-call budget |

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

### 7.1 FastAPI/SSE: 15 cases

`evals/test_server_e2e.py` crosses HTTP serialization and uses the real corpus
while stubbing only the external agent boundary. It checks health/stats,
document rows and Markdown anchors, structured viewer errors, full multi-turn
history/model forwarding, request validation, SSE ordering, correlation IDs
for reverse-order same-name tool results, bounded output previews, sanitized
exceptions, explicit empty completion, terminal `done`, and proxy/cache headers.

### 7.2 React DOM: 80 assertions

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
section, and terminal `done` in the final stream. The test is implemented, but
no pass is claimed here until a run artifact or captured pytest result exists.

## 8. Running the suite

Deterministic Python checks:

```bash
uv run pytest -q
uv run pytest evals/test_agentic_contracts.py evals/test_agentic_scoring.py -q
uv run pytest evals/test_ingestion_e2e.py evals/test_server_e2e.py \
  evals/test_cli_e2e.py -q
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

`[PENDING — not executed at the time of this document update]`

Fill this block only from the generated `summary.json` and preserve the run
directory. Do not infer a result from a console sample or from the two canaries.

```text
report directory:  evals/reports/<immutable-run-id>
model:             <summary.json:model>
corpus version:    <summary.json:corpus_version>
selected/not-run:  <summary.json values>
passed/rate:       <summary.json values>
mean + dimensions: <summary.json values>
category/domain:   <summary.json values>
attempt errors:    <summary.json values>
tokens/latency:    <summary.json values>
```

## 10. Verification snapshot for deterministic surfaces

At this update, `pytest --collect-only -q` discovers 377 Python tests. Collection
is not a pass claim. The targeted results that have been executed are:

```text
evals/test_agentic_contracts.py   124 passed
evals/test_server_e2e.py           15 passed
evals/test_ingestion_e2e.py         4 passed
evals/test_cli_e2e.py               4 passed
frontend npm run test:dom           80 PASS assertions
frontend npm run build               passed
live citation smoke                   1 passed in a normal localhost run
live-provider SSE smoke               implemented; no run result claimed here
```

The live citation case may appear as skipped under a restricted sandbox. A
fresh repository-wide `pytest -q` result should be recorded separately after
all concurrent code changes settle; the older `201 passed, 111 skipped`
snapshot referred to the former 100-case suite and must not be reused.

## 11. Report artifacts and provenance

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

## 12. Evolution for private/cloud deployment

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
