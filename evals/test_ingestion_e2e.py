"""Fresh-ingestion and atomic-publication system contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from docx import Document

from agent.corpus import CorpusStore
from agent.corpus import ingest
from agent.corpus import store as store_module


def _make_fixture_docx(path: Path) -> None:
    doc = Document()
    doc.add_heading("Purpose", level=1)
    doc.add_paragraph(
        "Atomic ingestion fixture references ECR-999 and requires five business days."
    )
    table = doc.add_table(rows=3, cols=3)
    table.cell(0, 0).text = "Requirement"
    table.cell(0, 1).text = "Result"
    table.cell(0, 2).text = "Disposition"
    table.cell(1, 0).text = "REQ-1"
    table.cell(1, 1).text = "42"
    table.cell(1, 2).text = "Pass"
    table.cell(2, 0).text = "REQ-1"
    table.cell(2, 1).text = "43"
    table.cell(2, 2).text = "Pass"
    table.cell(1, 0).merge(table.cell(2, 0))
    table.cell(0, 1).merge(table.cell(0, 2))
    doc.save(path)


def test_raw_docx_to_queryable_snapshot_is_complete_before_publish(tmp_path):
    source = tmp_path / "raw"
    destination = tmp_path / "converted_md"
    source.mkdir()
    destination.mkdir()
    (destination / "old-snapshot-sentinel").write_text("old", encoding="utf-8")
    _make_fixture_docx(source / "PLN-P01-999 - Atomic Test Plan_A-signed.docx")

    stats = ingest.convert_all_atomic(source, destination, verbose=False)

    assert stats["total_files"] == 1
    assert not (destination / "old-snapshot-sentinel").exists()
    assert (destination / "manifest.json").is_file()
    assert (destination / "refs.jsonl").is_file()
    assert (destination / "corpus.db").is_file()
    assert (destination / "PLN-P01-999@A" / "document.md").is_file()
    rows = [
        json.loads(line)
        for line in (destination / "PLN-P01-999@A" / "tables" / "table-001.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert any(cell.get("gridSpan") == 2 for row in rows for cell in row["cells"])
    assert any(cell.get("vMerge") for row in rows for cell in row["cells"])

    store = CorpusStore(destination)
    store.build()
    result = store.search("five business days", mode="exact")
    assert result["total"] == 1
    assert result["items"][0]["doc_id"] == "PLN-P01-999"
    assert store.trace("ECR-999")["target"]["kind"] == "referenced_but_missing"


def test_failed_conversion_preserves_live_snapshot(monkeypatch, tmp_path):
    source = tmp_path / "raw"
    destination = tmp_path / "converted_md"
    source.mkdir()
    destination.mkdir()
    sentinel = destination / "live-snapshot"
    sentinel.write_text("must survive", encoding="utf-8")

    def fail_mid_build(_source, staging, *, verbose):
        staging.mkdir(parents=True, exist_ok=True)
        (staging / "partial").write_text("not publishable", encoding="utf-8")
        raise RuntimeError("conversion failed")

    monkeypatch.setattr(ingest, "convert_all", fail_mid_build)
    with pytest.raises(RuntimeError, match="conversion failed"):
        ingest.convert_all_atomic(source, destination, verbose=False)

    assert sentinel.read_text(encoding="utf-8") == "must survive"
    assert not list(tmp_path.glob(".converted_md.staging-*"))
    assert not list(tmp_path.glob(".converted_md.previous-*"))


@pytest.mark.parametrize("should_fail", [False, True])
def test_index_publish_uses_unique_temp_and_never_clobbers_on_failure(
    monkeypatch, tmp_path, should_fail,
):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "manifest.json").write_text(json.dumps({
        "corpus_version": "fixture-v1", "documents": [], "doc_ids": {},
    }), encoding="utf-8")
    (corpus / "stats.json").write_text(json.dumps({
        "total_files": 0, "per_type": {}, "empty_files": [],
        "obsolete_files": 0, "dangling_doc_ids": 0,
    }), encoding="utf-8")
    db = corpus / "corpus.db"
    db.write_bytes(b"OLD-LIVE-DB")
    built_paths = []

    def fake_build(path, _corpus, _manifest):
        built_paths.append(path)
        path.write_bytes(b"PARTIAL" if should_fail else b"NEW-COMPLETE-DB")
        if should_fail:
            raise RuntimeError("index failed")

    monkeypatch.setattr(store_module.se, "build_index", fake_build)
    store = CorpusStore(corpus)
    if should_fail:
        with pytest.raises(RuntimeError, match="index failed"):
            store.build(force=True)
        assert db.read_bytes() == b"OLD-LIVE-DB"
    else:
        store.build(force=True)
        assert db.read_bytes() == b"NEW-COMPLETE-DB"

    assert len(built_paths) == 1
    assert built_paths[0].name.startswith(".corpus-index-")
    assert built_paths[0].name != "corpus.tmp"
    assert not built_paths[0].exists()

