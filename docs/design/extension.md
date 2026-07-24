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

§5 goes a level deeper on the question this raises in production: if the
sandbox no longer holds the files, *how does it see the corpus at all?*

## 5. Workspace materialization: how a sandbox sees a TB-scale corpus without copying it

The concrete production question: today a workspace **copies the customer's
files into a cloud VM / sandbox / container** so the agent can grep and read
them. At 100M documents this breaks twice — the sync is untenable, and grep on
a small sandbox is slow even after it lands.

Order-of-magnitude: 100M docs × ~50 KB ≈ **5 TB**. One full copy at a sustained
1 GB/s is ~83 minutes; at a more realistic 100 MB/s it is **~14 hours** — per
sandbox, per refresh. Multiply by tenants and by sessions and the model is dead
on arrival. Even if you paid it, `rg` over 5 TB is minutes of wall clock per
query at a few GB/s/core, and re-syncing "daily or shorter" means the copy is
stale for most of its life.

### 5.1 The decomposition that makes it tractable

Every fast-start system in production splits "the sandbox" into **three layers
with three different mechanisms**, and the architecture succeeds or fails on
keeping them separate:

| Layer | Size | Mechanism | Why |
|---|---|---|---|
| **Tooling image** (OS, runtime, our agent code) | ~GB | lazy-pull the image | Slacker (FAST '16) measured that pulling is **76% of container start time while only 6.4% of pulled bytes are ever read** — so stream it (that figure is for OS/runtime images; the *shape* generalizes to corpora, the number doesn't) |
| **Warm session state** (booted process, loaded prompt/tools) | ~100s MB | snapshot once, **fork per session** over copy-on-write | converts per-session cost from O(prepare) to O(delta): 100 ms–1 s starts instead of minutes |
| **Customer corpus** (the 5 TB) | ~TB | **never put it in either of the above** — reach it through a remote index + a read-only mount | any corpus snapshot is stale the moment it is taken, and per-tenant prebuilds multiply storage by tenants × configs |

The single most instructive data point is Google's: their CitC workspaces sit
over an **86 TB, ~1-billion-file** repository, and the **average workspace
contains fewer than 10 files**. They do not grep that mount either — Code
Search is a *separate indexed service*. Both halves of that sentence are the
answer to this problem.

### 5.2 Layer 1 & 2 — make the sandbox start instantly (solved, buy don't build)

| Technique | Production evidence |
|---|---|
| Lazy container image pull — **SOCI** (AWS), **eStargz/stargz-snapshotter**, **Nydus** (Alibaba/Ant), **GKE Image Streaming** | Ant Group: 3 GB image pull **255 s → 560 ms**; GKE: NVIDIA Triton 5.4 GB startup **191 s → 30 s**; Fargate+SOCI ~50% faster task launch (vendor); Grab: P95 start 29–34% faster |
| Content-addressed image FS (frontier) — **Modal ImageFS** | image = a **~5 MB index** of pointers into a global CAS; index loads 1–100 ms, FUSE mount ~2 ms, "a 1-minute process → ≤100 ms", ~2.5 GB/s |
| microVM snapshot + **UFFD** lazy page faulting — **Firecracker**, gVisor C/R, Lambda SnapStart | third-party: 2 GB guest restore **~7 s → <100 ms**; REAP (ASPLOS '21) working-set prefetch cuts cold start a further **3.7×** |
| Block-level CoW disk snapshots — **blockdiff** (Cognition/Devin) | 20 GB disk snapshot in **~200 ms** (vs 30+ min for AMI snapshots); Devin TTFM 25 s → 10 s |
| Prepared workspaces — Codespaces/Gitpod prebuilds, E2B, Modal, Daytona, Coder warm pools | E2B official: resume ≈1 s, pause ≈4 s per GiB RAM; overlayfs gives one read-only base + N thin writable layers with **shared page cache** |

Two failure modes every vendor documents and every architecture doc forgets:
**forked snapshots duplicate entropy** (UUIDs, session tokens, TLS state —
Firecracker calls multi-restore of one snapshot "insecure"; move unique-value
generation into post-restore hooks), and **a snapshot durably persists whatever
regulated data was in RAM/disk when it was taken** — making snapshot
encryption, TTL, and right-to-erasure a compliance surface, not an ops detail.

### 5.3 Layer 3 — the corpus: index-first, not bytes-first

**Remote grep is a solved commodity; shipping bytes is the anti-pattern.** A
trigram (or sparse-n-gram) index turns regex search from an O(corpus) scan into
an O(matches) lookup:

- Russ Cox's original: 420 MB corpus → **77 MB** trigram index. **Zoekt** (used
  by Sourcegraph, GitLab at 48 TB) is the mature open implementation.
- **GitHub Blackbird**: 115 TB / 15.5B documents → a **25 TB index that
  *includes* a compressed copy of the content**; serves **~640 QPS per 64-core
  host at ~100 ms p99 per shard**; ingests ~120k docs/s; full reindex ~18 h.
  That is ~0.01 QPS of brute-force grep turned into 640.
- Put that index in **object storage with an NVMe read-through cache** and
  thousands of mostly-idle tenants become economically trivial: turbopuffer
  reports **874 ms cold p50 → 14 ms warm p50** at ~**$70/TB-month vs ~$3,600**;
  Quickwit compresses 23 TB → 8.4 TB with a hotcache <0.1% of the data;
  Elastic's frozen tier claims ~16× cost reduction.

**Our tools are already this abstraction.** `search_corpus` /
`read_passages` / `trace_references` never touched a filesystem — swapping
SQLite FTS5 for Zoekt/OpenSearch/turbopuffer is a `CorpusStore` backend change,
not a redesign. That is the payoff of the facade (§1).

### 5.4 If you still want a filesystem: lazy VFS — but never grep it

There is a legitimate role for a mount: after the index returns 20 document
IDs, let file-oriented tooling read exactly those 20 with no sync job.

| Option | Notes |
|---|---|
| **EdenFS** (Meta, Sapling) | tens of millions of files; inodes start non-materialized; crucially it exposes **out-of-band Thrift APIs (`globFiles`, `getSHA1`, `getScmStatus`) so tools get names/hashes/status *without hydrating bytes***; `eden prefetch` bulk-warms by glob. Single-user, no ACL model, and local-store eviction is documented as unsolved |
| **JuiceFS / Alluxio / CubeFS** | real POSIX over object storage with a separate metadata engine (~100 µs metadata, up to 500B files) + NVMe cache. JuiceFS: 4 KB random read **~8 IOPS cold → ~12,000 IOPS warm** |
| **Mountpoint for S3 / gcsfuse / BlobFuse2 / S3 Files (GA 2026)** | great for large sequential reads; **terrible for metadata-heavy traversal** — third-party: reading 1,000 small files **87 s vs 4.3 s** native (~20×), ~1,400 read IOPS on 1 KB files |
| **CAS + Merkle input roots** (Bazel REAPI, Buildbarn/BuildBuddy) | the right abstraction for "give sandbox N a view of *this* document scope": scope = an input root digest; identical blobs are never re-fetched; content-defined chunking gives BuildBuddy **~85% dedup on large writes (~300 TiB/2 weeks avoided)** |

**The hard rule: a recursive `grep -r` over a lazy VFS is strictly worse than
both alternatives** — it hydrates the entire corpus one high-latency round trip
at a time. Microsoft's own trajectory is the cautionary tale: VFS for Git
(3.5M files / 270 GB Windows repo) was abandoned in favour of **Scalar +
partial clone + sparse-checkout** — declaring the subset beat virtualizing the
whole. Prefer *declared scope* over *transparent virtualization*.

### 5.5 Caching policy — LRU is the wrong default

Yes, an LRU cache tier is the instinct, and it is roughly right in shape and
wrong in detail:

1. **Plain LRU is not scan-resistant.** One agent running a full-corpus audit
   sweep evicts every other tenant's working set — at multi-tenant scale that
   is an *isolation* failure, not just a hit-rate dip. Default to **W-TinyLFU**
   (Caffeine — admission-controlled, adaptive, a decade in Cassandra/Kafka/
   HBase/Solr), **S3-FIFO/SIEVE** where lock-free throughput dominates (~6×
   LRU at 16 threads), or a block-structured pseudo-LRU for on-disk CAS
   (Buildbarn).
2. **Hit rate, not bandwidth, is the dominant variable** — JuiceFS measured GPU
   utilization **49% → 93.1% → 98.8%** as cache hit rate went 0% → 85% → 100%.
3. **Prefetch beats a bigger cache.** Uber went from ~65% to **>90%** hit rate
   by adding cache *filters* (restrict caching to hot tables), not more NVMe.
   Our equivalent is **scope-driven prefetch**: Stage A (§2) already computes
   the working set, so hydrate *that*, and **pin each tenant's currently-
   effective document set** (in a QMS the "current revision" set is small,
   stable, and disproportionately queried).
4. **Dedup collapses N sandboxes into one copy** — content-addressing +
   overlayfs page-cache sharing means 1,000 sessions on the same corpus share
   one physical copy. Caveats that matter here: **per-tenant CMK encryption
   collapses cross-tenant dedup to 1:1**, and cross-tenant dedup is a known
   *confirmation-of-file* side channel — so dedup **within** a tenant, and gate
   every CAS read on a per-tenant capability rather than on knowing a digest.

### 5.6 Freshness — nothing may be O(files)

The "re-sync everything daily" instinct is the actual root cause. Replace it:

- **Per-source delta cursors, never scans**: Microsoft Graph `deltaLink`
  (SharePoint/OneDrive), Drive changes page tokens, S3 Event Notifications /
  Metadata journal tables. Domain-specific and directly relevant here: **Veeva
  Vault Direct Data API** publishes transactionally-consistent **incremental
  extracts every 15 minutes** plus a daily full and a daily audit-log extract —
  a natural indexing SLA whose manifests double as a reconciliation check.
  (Trap worth knowing: polling VQL on `modified_date__v` is *not* safe — Veeva
  documents that commit time can differ from last-modified, and since v23.2 an
  upsert that changes nothing does not bump it.)
- **A replayable change log** (Kafka/CDC, keyed by document identity) between
  connectors and indexers: GitHub's Blackbird pipeline sustains 120k docs/s and
  cut crawled documents >50% via delta indexing; it is what makes "reindex
  everything with a new tokenizer" a background job instead of an outage.
- **Merkle/content-hash reconciliation as the only "full crawl" you ever run**:
  compare roots, descend only into differing subtrees. Cassandra's anti-entropy
  streams **~30 of 1M partitions** to repair one. This catches what delta
  tokens structurally cannot — dropped webhooks, connector bugs, silent
  corruption — and a signed daily root hash per tenant is a defensible GxP
  artifact.
- **Filesystem watchers are a dead end at this scale**: inotify pins ~1 KB of
  *unswappable* kernel memory per watch and is capped around 1M watches;
  Watchman documents tuning for ~10M files — two orders short of 100M, for one
  tenant, on one machine, watching a copy you shouldn't have made.

### 5.7 Why the mount is the wrong security boundary (the decisive argument)

Even if syncing were free, a raw corpus mount is unshippable for regulated
multi-tenant data:

- A mount grants **ambient, unattenuated, unauditable authority** over the
  union of everything the sync job could see (typically a service principal
  with `Files.Read.All`-class scope). The agent's per-request identity is
  invisible to the kernel, so `grep -r` happily returns documents the asking
  user may not open, and there is **no per-document authorization event to
  log** — a Part 11 problem, not merely a security one.
- OWASP's LLM Top 10 names both halves: **LLM01 prompt injection** (untrusted
  document content steering the next tool call) and **LLM08** multi-tenant
  context leakage, whose prescribed mitigations are "permission-aware stores"
  and "strict logical and access partitioning".
- The correct boundary is **early-bound ACLs in the index + a per-request user
  token evaluated inside the query pipeline** — Azure AI Search's
  `x-ms-query-source-authorization`, Graph connectors, Glean's zero-copy
  posture, GitHub's query rewriting plus post-aggregation recheck. Design for
  the documented failure mode, **ACL staleness**: inherited-scope permission
  changes often need an explicit resync, and **chunked documents leak unless
  the ACL field is projected onto every chunk**. Also state plainly that ACL
  trimming does not fix *upstream oversharing* — a permission-hygiene pass is a
  prerequisite, not an extra.

### 5.8 What we would actually build

```
per session:  fork a warm snapshot of the AGENT (100s of MB)     ~100ms–1s
per request:  SearchContext{tenant, principal, entitlements,
                            snapshot_id, deadline, trace_id}
corpus:       NEVER in the image or the snapshot
              ├─ index tier   Zoekt/OpenSearch/turbopuffer in object storage
              │               + NVMe read-through cache (W-TinyLFU),
              │               ACL-trimmed inside the query pipeline
              ├─ scope tier   Stage A (§2) → working-set materialization,
              │               CAS input-root digest, prefetched + pinned
              └─ byte tier    lazy read-only mount / ranged GET for the
                              handful of documents the index returned —
                              brute-force ripgrep ONLY over that handful
freshness:    delta cursors → change log → indexers; Merkle reconciliation;
              new snapshot_id per sync (citations stay verifiable)
```

**Rule of thumb to state out loud: any local copy of the customer corpus is a
bug.** The sandbox gets an *entitlement-scoped remote grep*, not a filesystem;
brute force is reserved for the few documents the index already selected, where
3–5 GB/s/core is plenty.

## 6. Serving 1k → 100k queries/day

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

## 7. Multi-tenancy, security, compliance (life-science non-negotiables)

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

## 8. Freshness & sync

Connector sync (webhook + periodic reconciliation crawl) feeds the ingestion
queue; content-hash idempotency (already in the manifest) makes re-syncs
cheap; each sync produces a new snapshot ID, re-runs the auto-generated
eval pack (counts/chains/dangling — eval.md §6.1) as a canary, and invalidates
affected working-set caches. Revision semantics get *better* at scale: source
systems (SharePoint versions, Documentum lifecycle states) provide authoritative
current/obsolete metadata, upgrading our filename heuristics to
`preferred_with_evidence` from the system of record — the 4-state model
already has the slot for it.

## 9. Local → cloud roadmap (stages with launch gates)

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
