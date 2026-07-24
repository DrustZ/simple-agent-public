"""Tier 1 — catalog invariants. Deterministic, no LLM.

Numbers are pinned from the GENERATED stats.json and cross-checked against
independent recounts of the raw corpus (never hand-maintained): a drift between
the two means an ingestion regression.
"""

from __future__ import annotations


def test_parse_coverage(stats, corpus_src):
    """Every real .docx must parse; total must match the raw directory."""
    raw = [p for p in corpus_src.glob("*.docx") if not p.name.startswith("~$")]
    assert stats["unparsed"] == []
    assert stats["total_files"] == len(raw) == 189


def test_ecr_counts_vs_recount(stats, corpus_src):
    n_raw = len(list(corpus_src.glob("ECR-*.docx")))
    assert stats["per_type"]["ECR"]["physical_files"] == n_raw == 3


def test_vvpr_count_semantics(stats, corpus_src):
    """The four count semantics diverge on VVPR — all four must be right."""
    v = stats["per_type"]["VVPR"]
    n_raw = len(list(corpus_src.glob("VVPR-*.docx")))
    assert v["physical_files"] == n_raw == 93
    assert v["logical_ids"] == 91          # one _B(1) duplicate + one two-rev ID
    assert v["non_empty_revisions"] == 74  # 19 empty VVPR files
    assert v["non_empty_logical_ids"] == 73
    assert v["preferred_ids"] == 72        # minus obsolete-only VVPR-SWV-032


def test_empty_docs_policy(stats, store):
    """Brief: 'Ignore all empty docs' — kept in catalog, excluded from defaults."""
    assert len(stats["empty_files"]) == 24
    assert "IFU-MX1@D" in stats["empty_files"]
    listed = store.list(doc_type="IFU")
    assert listed["items"] == []                       # both IFU revs are empty
    assert listed["counts"]["physical_files"] == 2     # ... but still counted
    assert listed["excluded_by_default"]["empty_files"] == 2


def test_obsolete_only_in_filenames(stats):
    assert stats["obsolete_files"] == 30


def test_all_obsolete_ids(store):
    """'Not marked obsolete' != current: these IDs have NO active revision."""
    for did in ("RSK-P01-010", "RSK-P01-011", "RSK-P01-012", "ESF-P01-003"):
        assert store.rollups[did]["resolution"]["state"] == "all_obsolete", did


def test_bom079_sw_version_beats_rev_letter(store):
    """Rev letter does not track recency: _P is v3.4.0, _M is the newer v4.0.0."""
    r = store.rollups["BOM-079"]["resolution"]
    assert r["state"] == "preferred_with_evidence"
    assert r["preferred_rev"] == "M"
    assert "sw_version" in r["basis"]


def test_bom055_is_ambiguous_not_silent(store):
    """Three coexisting non-obsolete revs -> candidates + reasons, no silent pick."""
    r = store.rollups["BOM-055"]["resolution"]
    assert r["state"] == "ambiguous"
    assert r["preferred_rev"] is None
    assert set(r["candidates"]) == {"E", "F", "G"}


def test_duplicate_deduped(stats):
    assert stats["duplicates"] == ["VVPR-SWV-027@B.1"]


def test_dangling_references_exist(stats):
    """Hundreds of cited doc IDs have no file — absence must be provable."""
    assert stats["dangling_doc_ids"] > 300


def test_stats_match_store_counts(stats, store):
    """list() count semantics must agree with the generated stats for every type."""
    for t, expected in stats["per_type"].items():
        got = store.list(doc_type=t)["counts"]
        assert got["physical_files"] == expected["physical_files"], t
        assert got["logical_ids"] == expected["logical_ids"], t
        assert got["preferred_ids"] == expected["preferred_ids"], t
