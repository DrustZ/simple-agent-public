"""Versioned, retrieval-only evaluation with live-audited passage labels.

The benchmark calls only ``CorpusStore.resolve`` and ``CorpusStore.search``;
there is no model, agent planner, answer grader, or dependency on agentic cases.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


HERE = Path(__file__).resolve().parent
DEFAULT_GOLD = HERE / "gold_v1.jsonl"
DEFAULT_META = HERE / "gold_v1.meta.json"
K_VALUES = (1, 3, 5, 10)


@dataclass(frozen=True)
class GoldPassage:
    doc_id: str
    rev: str
    locator: str
    support_patterns: tuple[str, ...]

    @property
    def document_key(self) -> tuple[str, str]:
        return self.doc_id, self.rev


@dataclass(frozen=True)
class RetrievalCase:
    id: str
    slice: str
    adapter: str
    query: str
    gold: tuple[GoldPassage, ...]
    mode: str = "bm25"
    include_obsolete: bool = False


def load_dataset(
    gold_path: Path | str = DEFAULT_GOLD,
    meta_path: Path | str | None = None,
) -> tuple[dict[str, Any], tuple[RetrievalCase, ...]]:
    gold_path = Path(gold_path)
    meta_path = Path(meta_path) if meta_path else gold_path.with_name(
        gold_path.name.replace(".jsonl", ".meta.json")
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    cases = []
    for line_no, line in enumerate(gold_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{gold_path}:{line_no}: invalid JSON: {exc}") from exc
        labels = tuple(
            GoldPassage(
                doc_id=g["doc_id"],
                rev=g["rev"],
                locator=g["locator"],
                support_patterns=tuple(g["support_patterns"]),
            )
            for g in row["gold"]
        )
        cases.append(RetrievalCase(
            id=row["id"],
            slice=row["slice"],
            adapter=row["adapter"],
            query=row["query"],
            gold=labels,
            mode=row.get("mode", "bm25"),
            include_obsolete=bool(row.get("include_obsolete", False)),
        ))
    return meta, tuple(cases)


def validate_dataset(store: Any, meta: dict[str, Any], cases: Iterable[RetrievalCase]) -> None:
    """Fail closed on drift, duplicate IDs, dead locators, or unsupported gold."""
    cases = tuple(cases)
    errors: list[str] = []
    if meta.get("corpus_version") != store.corpus_version:
        errors.append(
            f"corpus version mismatch: gold={meta.get('corpus_version')} "
            f"live={store.corpus_version}"
        )
    if meta.get("case_count") != len(cases):
        errors.append(f"case_count says {meta.get('case_count')}, loaded {len(cases)}")
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        errors.append("duplicate case IDs")
    allowed_adapters = {"catalog", "content"}
    allowed_modes = {"bm25", "exact"}
    for case in cases:
        if case.adapter not in allowed_adapters:
            errors.append(f"{case.id}: unknown adapter {case.adapter!r}")
        if case.mode not in allowed_modes:
            errors.append(f"{case.id}: unknown mode {case.mode!r}")
        if not case.query.strip() or not case.gold:
            errors.append(f"{case.id}: empty query or gold")
        for gold in case.gold:
            citation = {
                "doc_id": gold.doc_id,
                "rev": gold.rev,
                "locator": gold.locator,
            }
            if not store.locator_valid(citation):
                errors.append(
                    f"{case.id}: dead locator {gold.doc_id} Rev {gold.rev} "
                    f"{gold.locator}"
                )
                continue
            text = store.span_at(gold.doc_id, gold.rev, gold.locator) or ""
            for pattern in gold.support_patterns:
                if re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL) is None:
                    errors.append(
                        f"{case.id}: /{pattern}/ not supported at "
                        f"{gold.doc_id} Rev {gold.rev} {gold.locator}"
                    )
    expected_slices = meta.get("slices", {})
    observed: dict[str, int] = defaultdict(int)
    for case in cases:
        observed[case.slice] += 1
    if dict(observed) != expected_slices:
        errors.append(f"slice counts differ: expected={expected_slices}, live={dict(observed)}")
    if errors:
        raise AssertionError("retrieval gold validation failed:\n- " + "\n- ".join(errors))


def _preferred_revision(store: Any, doc_id: str) -> str | None:
    rollup = store.rollups.get(doc_id)
    if not rollup:
        return None
    resolution = rollup["resolution"]
    preferred = resolution.get("preferred_rev")
    if preferred:
        return preferred
    candidates = resolution.get("candidates") or []
    return candidates[-1] if resolution.get("state") == "all_obsolete" and candidates else (
        candidates[0] if candidates else None
    )


def retrieve(store: Any, case: RetrievalCase, limit: int = 10) -> list[dict[str, Any]]:
    if case.adapter == "catalog":
        response = store.resolve(case.query)
        doc_ids = [response["doc_id"]] if response.get("found") else [
            item["doc_id"] for item in response.get("candidates", [])
        ]
        return [
            {"doc_id": doc_id, "rev": _preferred_revision(store, doc_id),
             "locator": None, "rank": rank}
            for rank, doc_id in enumerate(doc_ids[:limit], 1)
        ]
    response = store.search(
        case.query,
        mode=case.mode,
        include_obsolete=case.include_obsolete,
        limit=limit,
    )
    return [
        {"doc_id": item["doc_id"], "rev": item["rev"],
         "locator": item["citation"]["locator"], "rank": rank}
        for rank, item in enumerate(response.get("items", []), 1)
    ]


def _table_range(locator: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"t:(\d+):r:(\d+)(?:-(\d+))?", locator)
    if not match:
        return None
    table, start, end = match.groups()
    return int(table), int(start), int(end or start)


def locator_covers(retrieved: str | None, gold: str) -> bool:
    if not retrieved:
        return False
    if retrieved == gold:
        return True
    got_range, gold_range = _table_range(retrieved), _table_range(gold)
    if got_range and gold_range and got_range[0] == gold_range[0]:
        return got_range[1] <= gold_range[1] and got_range[2] >= gold_range[2]
    return False


def _rank_metrics(
    ranked: list[Any], relevant: set[Any], k_values: tuple[int, ...] = K_VALUES,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for k in k_values:
        hits = len(set(ranked[:k]) & relevant)
        out[f"Recall@{k}"] = hits / len(relevant) if relevant else 0.0
    first = next((idx for idx, item in enumerate(ranked[:10], 1) if item in relevant), None)
    out["MRR@10"] = 1.0 / first if first else 0.0
    dcg = sum(1.0 / math.log2(rank + 1) for rank, item in enumerate(ranked[:10], 1)
              if item in relevant)
    ideal = sum(1.0 / math.log2(rank + 1)
                for rank in range(1, min(len(relevant), 10) + 1))
    out["nDCG@10"] = dcg / ideal if ideal else 0.0
    return out


def score_case(case: RetrievalCase, results: list[dict[str, Any]]) -> dict[str, Any]:
    doc_gold = {gold.document_key for gold in case.gold}
    ranked_docs: list[tuple[str, str]] = []
    for item in results:
        key = (item["doc_id"], item["rev"])
        if key not in ranked_docs:
            ranked_docs.append(key)
    doc_metrics = _rank_metrics(ranked_docs, doc_gold)
    passage_metrics = None
    if case.adapter == "content":
        passage_metrics = {}
        for k in K_VALUES:
            matched = {
                idx for idx, gold in enumerate(case.gold)
                if any(
                    item["doc_id"] == gold.doc_id
                    and item["rev"] == gold.rev
                    and locator_covers(item["locator"], gold.locator)
                    for item in results[:k]
                )
            }
            passage_metrics[f"PassageRecall@{k}"] = len(matched) / len(case.gold)
    return {
        "id": case.id,
        "slice": case.slice,
        "adapter": case.adapter,
        "query": case.query,
        "gold": [
            {"doc_id": g.doc_id, "rev": g.rev, "locator": g.locator}
            for g in case.gold
        ],
        "results": results,
        "metrics": doc_metrics,
        "passage_metrics": passage_metrics,
    }


def _macro(rows: list[dict[str, Any]], field: str) -> dict[str, float]:
    present = [row[field] for row in rows if row.get(field)]
    keys = sorted({key for metrics in present for key in metrics})
    return {
        key: round(sum(metrics[key] for metrics in present) / len(present), 6)
        for key in keys
    } if present else {}


def run_benchmark(
    store: Any,
    meta: dict[str, Any],
    cases: Iterable[RetrievalCase],
    report_dir: Path | str | None = None,
) -> dict[str, Any]:
    cases = tuple(cases)
    validate_dataset(store, meta, cases)
    rows = [score_case(case, retrieve(store, case)) for case in cases]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["slice"]].append(row)
    summary = {
        "benchmark_id": meta["benchmark_id"],
        "version": meta["version"],
        "corpus_version": store.corpus_version,
        "query_count": len(rows),
        "overall": _macro(rows, "metrics"),
        "passage_overall": _macro(rows, "passage_metrics"),
        "by_slice": {
            name: {
                "queries": len(slice_rows),
                **_macro(slice_rows, "metrics"),
                **_macro(slice_rows, "passage_metrics"),
            }
            for name, slice_rows in sorted(grouped.items())
        },
        "independence_limit": meta["independence_limit"],
        "cases": rows,
    }
    if report_dir:
        report_dir = Path(report_dir)
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "results.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (report_dir / "summary.md").write_text(
            render_markdown(summary), encoding="utf-8"
        )
    return summary


def render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Retrieval benchmark {summary['version']}",
        "",
        f"- Corpus: `{summary['corpus_version']}`",
        f"- Queries: {summary['query_count']}",
        f"- Limitation: {summary['independence_limit']}",
        "",
        "## Overall document retrieval",
        "",
        "| Recall@1 | Recall@3 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 |",
        "|---:|---:|---:|---:|---:|---:|",
        "| " + " | ".join(f"{summary['overall'][key]:.3f}" for key in
                             ("Recall@1", "Recall@3", "Recall@5", "Recall@10",
                              "MRR@10", "nDCG@10")) + " |",
        "",
        "Passage recall is reported only for content-search cases because the catalog adapter returns documents, not locators.",
        "",
        "## Slice metrics",
        "",
        "| Slice | n | R@1 | R@3 | R@5 | R@10 | MRR@10 | nDCG@10 | Passage R@10 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, metrics in summary["by_slice"].items():
        passage_at_10 = metrics.get("PassageRecall@10")
        passage_cell = f"{passage_at_10:.3f}" if passage_at_10 is not None else "—"
        lines.append(
            f"| {name} | {metrics['queries']} | {metrics['Recall@1']:.3f} | "
            f"{metrics['Recall@3']:.3f} | {metrics['Recall@5']:.3f} | "
            f"{metrics['Recall@10']:.3f} | {metrics['MRR@10']:.3f} | "
            f"{metrics['nDCG@10']:.3f} | {passage_cell} |"
        )
    lines += ["", "## Rank-1 misses and incomplete multi-gold retrieval", ""]
    rank_one_misses = [
        row for row in summary["cases"]
        if row["metrics"]["Recall@1"] < 1.0
        or (row["passage_metrics"] and row["passage_metrics"]["PassageRecall@1"] < 1.0)
    ]
    if not rank_one_misses:
        lines.append("No document or passage Recall@1 misses.")
    else:
        for row in rank_one_misses:
            first = row["results"][0] if row["results"] else {}
            passage = (row["passage_metrics"] or {}).get("PassageRecall@1")
            passage_text = f"{passage:.3f}" if passage is not None else "n/a"
            lines.append(
                f"- `{row['id']}` ({row['slice']}): document R@1="
                f"{row['metrics']['Recall@1']:.3f}, passage R@1={passage_text}; "
                f"first result `{first.get('doc_id', 'NONE')}` "
                f"`{first.get('locator') or 'document-level'}`"
            )
    lines += ["", "## Recall@10 failures", ""]
    failures = [row for row in summary["cases"]
                if row["metrics"]["Recall@10"] < 1.0
                or (row["passage_metrics"] and row["passage_metrics"]["PassageRecall@10"] < 1.0)]
    if not failures:
        lines.append("No Recall@10 or passage Recall@10 failures.")
    else:
        for row in failures:
            lines.append(
                f"- `{row['id']}` ({row['slice']}): document R@10="
                f"{row['metrics']['Recall@10']:.3f}, passage R@10="
                f"{(row['passage_metrics'] or {}).get('PassageRecall@10', float('nan')):.3f}"
            )
    return "\n".join(lines) + "\n"
