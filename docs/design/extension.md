# Extension — From Work Trial to Product Scale

> Design considerations for the realistic setting: everything runs in the
> cloud, the corpus is 100M+ documents across domains and tenants, tools can't
> grep a local disk, and the system serves 1k → 100k user queries/day.

## 1. What changes and what survives

| Dimension | Trial | Product |
|---|---|---|
| Corpus | 189 local docx | ~100M docs: QMS + clinical + regulatory + literature, per-tenant, in SharePoint/Drive/Documentum/S3 |
| Locality | agent + files + index on one laptop | agent runtime, indexes, and object storage in cloud; nothing is a local filesystem |
| Users | 1 | 1k–100k queries/day, multi-tenant, ACL-scoped |
| Freshness | one-shot ingest | continuous connector sync |

**What survives is the business-semantic contract, not the runtime protocol.**
The deterministic contracts (count semantics, evidence locators, revision
uncertainty, scoped abstention), the 5-tool *semantics*, the playbook prompt,
and the eval philosophy carry over. The runtime interface does NOT: today's
code has a process-global `CorpusStore` singleton (`tools.py:get_store`), a
module-global agent with no authentication and `CORS=*` (`server.py`), sync
sqlite calls, and transparent integer cursors. Cloud tools become
**request-scoped and async**:

```
SearchContext {
  tenant_id, principal_id, entitlement_version,
  snapshot_id, deadline, trace_id
}
```

Every tool call takes a SearchContext; add connection pooling, opaque signed
cursors (they encode snapshot + scope, so clients can't forge offsets across
snapshots), timeouts + cancellation propagated from `deadline`, per-tenant
quotas, and a structured error protocol (retryable vs terminal, with trace
IDs). That is a re-plumbing of the tool layer around unchanged semantics.

## 2. The core pattern at scale: scope → materialize a subproject → run the trial design on it

You cannot (and should not) run an agentic loop against 100M documents. The
production shape is a **two-stage funnel** that reproduces this trial's setup
dynamically:

```
Stage A: SCOPING (index-side, no LLM or 1 cheap call)
  tenant + ACL filter                      100M -> ~1M   (hard boundary, free)
  domain/project/doctype/date facets        1M -> ~50k   (metadata catalog)
  coarse hybrid retrieval (BM25 + ANN)     50k -> ~2k    (query-conditioned)
  reference-graph expansion (1-2 hops)      2k -> ~3k    (pull cited neighbors:
                                                          revisions, ECRs, trace rows)

Stage B: MATERIALIZED WORKING SET ("subproject")
  = exactly what converted_md/ + corpus.db are in this repo, built on ~3k docs:
    catalog slice + row slice + scoped FTS/vector index + refs subgraph,
    pinned to a snapshot_id (our corpus_version)
  cache key MUST include the principal's access, not just the data:
    tenant_id + entitlement_digest + snapshot_id
    + query/scope + model/prompt/policy_version
  ACL changes invalidate affected entries; on any cache hit, every citation's
  access is RE-VERIFIED against current entitlements before serving — a cached
  answer must never leak a document the user lost (or never had) access to

Stage C: the trial's agentic loop runs UNCHANGED against the working set
  list_documents / search_corpus / read_passages / revision_history / trace
  -> same contracts, same citations, same evals
```

Why this shape: the expensive properties we rely on — *exhaustive* counts,
anti-joins, graph walks — are only tractable on a bounded set. Stage A is
allowed to be recall-oriented and approximate; Stage B restores the
closed-world guarantees **and scopes them honestly** ("within project P01's
1,204 documents..."). Enumeration answers state the working-set boundary the
same way they state count semantics today. For queries that are *global*
("how many CAPAs company-wide?"), Stage A routes straight to the global
catalog — counts always come from catalogs at whatever scope, never from
retrieval.

Precompute the heavy Stage-A units offline: per-project materialized views
(the QMS for device X), since real usage clusters by project — most
"subprojects" are built once per sync, not per query.

## 3. Cloud backend mapping

| Trial component | Product backend | Notes |
|---|---|---|
| `converted_md/` files | object store (S3/GCS): normalized text + parquet row layer | content-hash keyed (we already hash) → idempotent re-ingest |
| ingestion script | event-driven pipeline: connector webhooks → queue → stateless workers | per-file conversion is embarrassingly parallel; ~100M docs × ~1s = one-time backfill on a worker fleet |
| SQLite catalog | Postgres (partitioned per tenant) | catalog + resolution + refs are relational; anti-joins stay SQL |
| FTS5 BM25 | OpenSearch / Vespa / Turbopuffer (per-tenant indexes or routing-key shards) | BM25 + filters + snippets are table stakes |
| (P2) embeddings | pgvector / dedicated ANN in same store | ~100M docs × ~10 chunks × 1k dims ≈ multi-TB: embed selectively (titles + section heads first, full text for hot projects) |
| refs edge list | Postgres edge table (+ graph DB only if traversal depth demands) | 1–2 hop expansions are indexed joins |
| `corpus_version` | per-tenant snapshot IDs from the sync pipeline | citations pin snapshot; answers remain auditable after re-sync |

## 4. The "grep is slow now" problem — tool latency in the cloud

The trial's tools were never filesystem grep — they're index queries behind a
facade, which is exactly what makes them portable. Still, cloud adds 5–50ms+
per hop and the agentic loop multiplies it. Mitigations, in order of value:

1. **Co-locate agent runtime with indexes** (same region/VPC): tool RTT stays
   single-digit ms; never cross-region between LLM loop and data plane.
2. **Fewer, fatter tool calls:** batched variants (`read_passages` accepting
   multiple locators; `trace` returning both directions + statuses in one
   call — already its shape) beat chatty micro-calls when each hop costs RTT.
3. **Working-set cache (Stage B) is the big one:** after materialization, all
   hops hit a small, hot, per-project index (memory/NVMe), restoring
   local-like latency for the whole session.
4. **Catalog fast-paths without the agent:** known-item and enumeration —
   the majority of production traffic per the personas — can be answered by
   catalog queries + a single formatting call (or none). Reserve the full
   loop for R3/R4/R6-class questions.
5. **Parallel tool execution** where hops are independent (LangGraph supports
   concurrent tool calls; our tools are read-only and thread-safe already).
6. **Prompt caching:** system prompt + tool schemas are static per session;
   provider-side caching cuts per-hop input cost and TTFT.

## 5. Serving 1k → 100k queries/day

Load math: 100k/day ≈ 1.2 QPS average, 20–50 QPS peak. Index QPS is trivial at
this scale; **LLM tokens are the bottleneck and the bill.**

Naive cost: 100k agentic queries × ~$0.2 (sonnet-class, 5–15 calls) ≈
$20k/day — unshippable. The tiered path:

| Tier | Traffic share (personas suggest) | Mechanism | Est. cost/query |
|---|---|---|---|
| T0 cached | 10–20% | semantic/exact answer cache keyed (tenant, snapshot, normalized query) | ~$0 |
| T1 catalog fast-path | 40–50% | known-item / enumeration / status via catalog + small-model formatting | <$0.01 |
| T2 single-shot search | 20–30% | scoped hybrid retrieval + one synthesis call with citations | ~$0.02–0.05 |
| T3 full agentic | 10–20% | trial pattern on the working set (traceability, cross-doc, revision forensics) | ~$0.1–0.5 |

Router = cheap classifier (small model / heuristics on query shape) with
"escalate on failure" — a T2 answer that can't meet the citation contract
auto-escalates to T3 rather than shipping uncited prose. Blended cost lands
around $0.02–0.06/query → $2–6k/day at 100k queries, and T3 capacity is a
budgetable dial. Additional levers: per-tenant token budgets/rate limits,
async "deep report" mode for heavy R6 jobs (minutes, queued, cheaper batch
pricing), model routing per role (small model in the loop, larger for final
synthesis).

## 6. Multi-tenancy, security, compliance (life-science non-negotiables)

- **ACL trimming inside the tools, not the prompt:** every catalog/index query
  carries the user's effective permissions (document-level security from the
  source connectors). The agent physically cannot retrieve what the user can't
  see — prompt-level filtering is not a security boundary.
- **Tenant isolation:** per-tenant indexes/partitions and encryption keys; no
  cross-tenant embedding space; deployable in-VPC for regulated customers.
- **Evidence traceability ≠ audit trail:** the citation contract (snapshot ID +
  doc + rev + row locator + span hash) provides *evidence traceability* for
  answers. A regulated deployment additionally requires a separate validated,
  append-only **operational audit trail** — 21 CFR Part 11 also covers identity
  management, secure timestamps, change records, system validation, record
  retention, and electronic signatures, none of which a citation format
  satisfies by itself.
- **Model boundary:** LLM/judge endpoints inside the approved boundary
  (Bedrock/Vertex private endpoints or self-hosted); no training on customer
  data; evals run in-boundary (see eval.md §6).

## 7. Freshness & sync

Connector sync (webhook + periodic reconciliation crawl) feeds the ingestion
queue; content-hash idempotency (already in the manifest) makes re-syncs
cheap; each sync produces a new snapshot ID, re-runs the auto-generated
eval pack (counts/chains/dangling — eval.md §6.1) as a canary, and invalidates
affected working-set caches. Revision semantics get *better* at scale: source
systems (SharePoint versions, Documentum lifecycle states) provide authoritative
current/obsolete metadata, upgrading our filename heuristics to
`preferred_with_evidence` from the system of record — the 4-state model
already has the slot for it.

## 8. Local → cloud roadmap (stages with launch gates)

| Stage | Core evolution | Launch gate |
|---|---|---|
| 0. Contract hardening | SearchContext, snapshot pinning, ACL hooks, span hashes, opaque cursors, structured error protocol | local & cloud pass the SAME contract test suite |
| 1. Single-tenant shadow | object store + Postgres catalog + versioned OpenSearch index behind `CorpusStore` | counts / revision resolution / citations at 100% parity with local |
| 2. Incremental ingestion | webhooks + delta checkpoints, tombstones, ACL-change events, DLQ, replay | create / update / delete / rename / ACL-change all covered by sync tests |
| 3. Multi-tenant security | authN/authZ, row/doc-level security, KMS per tenant, ACL-aware caches, tenant cells | zero tolerance on unauthorized-retrieval tests |
| 4. Scaled retrieval | exact scoping separated from approximate evidence search; BM25 → RRF hybrid → reranker | held-out Recall@k, p95 latency, cost per query all at target |
| 5. Durable workflows | queued deep reports, checkpoints, retry/cancel, human approval steps | failure-recovery drills + budget SLOs pass |
| 6. Scale / DR | shard/cell architecture, multi-region, backup/restore, rollback | RPO/RTO targets + failure drills pass |

**Multi-agent is deliberately NOT the default scaling strategy.** Scale the
data plane, parallel tool calls, and deterministic fast paths first; reserve
bounded specialist workers for independently-partitionable long jobs (deep
reports), where checkpointing and budgets are enforceable.
