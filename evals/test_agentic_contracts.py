"""Free deterministic lint/oracle checks for the 100-case E2E pack."""

from __future__ import annotations

from collections import Counter

import pytest

from evals.agentic.cases import CASES, CATEGORIES, PROFESSIONAL_DOMAINS
from evals.agentic.scoring import verify_case_gold


def test_operation_categories_have_depth():
    counts = Counter(case.category for case in CASES)
    assert counts == {
        category: (30 if category == "professional_qa" else 10)
        for category in CATEGORIES
    }


def test_case_ids_unique_and_contracts_nonempty():
    assert len({case.id for case in CASES}) == len(CASES) == 120
    for case in CASES:
        assert case.user_turns, case.id
        assert case.answer_checks, case.id
        assert case.observations, case.id
        assert all(check.critical for check in case.answer_checks), case.id
        assert case.pass_threshold >= 0.85, case.id


def test_professional_gold_is_corpus_grounded():
    professional = [case for case in CASES if case.category == "professional_qa"]
    assert len(professional) == 30
    assert all(case.sources for case in professional)
    assert all(case.required_source_count >= 1 for case in professional)
    counts = Counter(case.domain for case in professional)
    assert counts == {domain: 5 for domain in PROFESSIONAL_DOMAINS}
    # Real work varies the search operation inside every business domain.
    for domain in PROFESSIONAL_DOMAINS:
        workflows = {
            tag for case in professional if case.domain == domain
            for tag in case.tags if tag.startswith("operation:")
        }
        assert len(workflows) >= 3, (domain, workflows)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case_gold_still_matches_corpus(case, store):
    """A corpus rebuild may invalidate gold; drift must fail loudly."""
    assert verify_case_gold(case, store) == []


def test_compiled_agent_tool_surface_is_explicit():
    """DeepAgents appends built-ins; pin the actual surface, not CORE_TOOLS only."""
    from dotenv import load_dotenv

    load_dotenv()
    from agent.core import make_agent

    agent = make_agent()
    actual = set(agent.nodes["tools"].bound.tools_by_name)
    assert actual == {
        "write_todos", "ls", "read_file", "write_file", "edit_file", "glob",
        "grep", "execute", "task", "list_documents", "search_corpus",
        "search_multi", "read_passages", "resolve_document",
        "get_revision_history", "trace_references",
    }
    # Search cases explicitly prohibit filesystem/code-execution tools even
    # though the general DeepAgents profile exposes them.
    forbidden = set(CASES[0].forbidden_tools)
    assert {"write_file", "edit_file", "execute", "grep", "read_file"} <= forbidden
