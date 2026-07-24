# Retrieval-only benchmark

This suite measures the retrieval layer without an LLM, agent trajectory, or
answer grader. `gold_v1.jsonl` contains 30 evaluation-only queries in five
balanced slices. Each relevance label pins a document ID, file revision,
locator, and support regex. The runner refuses to score if the corpus version
drifts or any gold evidence stops resolving.

Run it from the repository root:

```bash
PYTHONPATH=src .venv/bin/python -m evals.run_retrieval_benchmark \
  --report-dir evals/reports/retrieval-benchmark-20260724
```

Document metrics are macro Recall@1/3/5/10, MRR@10, and binary nDCG@10.
Content-search cases also report passage Recall@k using revision-aware locator
containment. Catalog cases have no passage metric because `resolve` returns
ranked documents rather than locators.

This is an author-curated offline holdout built from the current synthetic
corpus, not an independent SME-adjudicated benchmark. Freeze v1 before tuning;
add new queries or changed labels as v2 rather than editing results in place.
Labels are positive judgments rather than a pooled judgment set, so v1 treats
unlisted results as non-relevant; a larger benchmark should pool top results
from multiple retrievers and adjudicate hard negatives before comparing nDCG.
