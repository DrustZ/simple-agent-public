"""Eval fixtures + gating.

Tiers (docs/design/03-implementation.md §5):
  Tier 1  catalog invariants   deterministic, no LLM, always run
  Tier 2  acceptance matrix    deterministic, no LLM, always run
  Tier 3  E2E agent            real LLM calls, @pytest.mark.llm, gated:

      RUN_LLM_EVALS=1 uv run pytest evals/ -v
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONVERTED = ROOT / "medAIdata" / "converted_md"


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "agentic_e2e" in item.keywords:
            if os.environ.get("RUN_AGENTIC_EVALS") != "1":
                item.add_marker(pytest.mark.skip(
                    reason="120-case real-agent eval; set RUN_AGENTIC_EVALS=1 to run"
                ))
        elif "llm" in item.keywords and os.environ.get("RUN_LLM_EVALS") != "1":
            item.add_marker(pytest.mark.skip(
                reason="LLM eval; set RUN_LLM_EVALS=1 to run"
            ))


@pytest.fixture(scope="session")
def store():
    if not (CONVERTED / "manifest.json").exists():
        pytest.skip("corpus artifacts missing — run scripts/build_corpus.py")
    from agent.corpus import CorpusStore
    s = CorpusStore(CONVERTED)
    s.build()
    return s


@pytest.fixture(scope="session")
def stats():
    return json.loads((CONVERTED / "stats.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def corpus_src():
    return ROOT / "medAIdata"
