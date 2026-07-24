"""Deterministic black-box contracts for the project's command-line surfaces.

The interactive ``chat`` command requires a model provider once a question is
submitted, so its deterministic contract is argument parsing.  The corpus
builder is exercised end to end in subprocesses: raw DOCX -> published
artifacts -> real ``CorpusStore`` query, without patching implementation code.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from docx import Document

from agent.corpus import CorpusStore


ROOT = Path(__file__).resolve().parent.parent
BUILD_CLI = ROOT / "scripts" / "build_corpus.py"


def _run(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def _write_source_docx(path: Path) -> None:
    doc = Document()
    doc.add_heading("Purpose", level=1)
    doc.add_paragraph(
        "CLI end-to-end fixture contains the unique delta calibration evidence."
    )
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Requirement"
    table.cell(0, 1).text = "Result"
    table.cell(1, 0).text = "REQ-CLI-1"
    table.cell(1, 1).text = "Pass"
    doc.save(path)


@pytest.mark.parametrize(
    ("args", "expected_code", "expected_text"),
    [
        (("-m", "agent.cli", "--help"), 0, "CLI Chat Agent"),
        (("-m", "agent.cli", "--not-a-real-option"), 2, "unrecognized arguments"),
    ],
)
def test_chat_cli_argument_contract(args, expected_code, expected_text):
    """Help is offline-safe; invalid flags use argparse's stable exit code 2."""
    result = _run(*args)

    assert result.returncode == expected_code
    assert expected_text in result.stdout + result.stderr


def test_build_corpus_cli_publishes_queryable_snapshot_and_is_idempotent(tmp_path):
    source = tmp_path / "raw"
    output = tmp_path / "converted"
    source.mkdir()
    _write_source_docx(source / "PLN-P01-997 - CLI Calibration Plan_A-signed.docx")
    command = (
        str(BUILD_CLI),
        "--source-dir",
        str(source),
        "--output-dir",
        str(output),
    )

    first = _run(*command)

    assert first.returncode == 0, first.stderr
    assert "converted 1 files" in first.stdout
    assert "index ready:" in first.stdout
    assert (output / "corpus.db").is_file()

    # Validate the subprocess output through the production facade rather than
    # merely asserting that files were written.
    store = CorpusStore(output)
    result = store.search("unique delta calibration", mode="exact")
    assert result["total"] == 1
    assert result["items"][0]["doc_id"] == "PLN-P01-997"

    second = _run(*command)
    assert second.returncode == 0, second.stderr
    assert "conversion up to date (1 files" in second.stdout


def test_build_corpus_cli_returns_quality_failure_for_unparsed_source(tmp_path):
    source = tmp_path / "raw"
    output = tmp_path / "converted"
    source.mkdir()
    # A valid OOXML file with an out-of-contract filename isolates filename
    # quality handling from parser corruption and should be a controlled exit.
    _write_source_docx(source / "unknown-document.docx")

    result = _run(
        str(BUILD_CLI),
        "--source-dir",
        str(source),
        "--output-dir",
        str(output),
    )

    assert result.returncode == 1
    assert "converted 0 files" in result.stdout
    assert "unparsed=['unknown-document.docx']" in result.stdout
    assert "Traceback" not in result.stderr
    # The non-zero status reports source quality; atomic publication still
    # leaves a structurally complete snapshot for forensic inspection.
    assert (output / "manifest.json").is_file()
    assert (output / "corpus.db").is_file()

