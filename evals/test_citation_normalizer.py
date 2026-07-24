"""Contract tests for the production citation repair pass.

The repair pass sits between the model and every consumer of an answer (HTTP,
UI, evaluation runner), so its invariants matter more than its convenience:
it must never invent evidence and never lose a claim.
"""

from __future__ import annotations

import pytest

from agent.citations import finalize_answer, normalize_answer
from agent.tools import get_store


@pytest.fixture(scope="module")
def store():
    return get_store()


def _one(store, text):
    out, stats = normalize_answer(text, store)
    return out, stats


def test_bare_section_locator_becomes_chunk_addressed(store):
    """`s:Heading` resolves as a fallback but is not what any tool emits."""
    out, stats = _one(store, "Scope [PLN-P01-061 Rev E, s:Project Description].")
    assert "s:Project Description#0" in out
    assert stats["locator_canonicalized"] == 1
    assert store.span_at("PLN-P01-061", "E", "s:Project Description#0")


def test_status_marker_moves_outside_the_bracket(store):
    """The citation grammar has three fields; status is prose beside it."""
    out, _ = _one(store, "Row [RSK-P01-010 Rev E (Obsolete), t:1:r:10] applies.")
    assert "[RSK-P01-010 Rev E, t:1:r:10] (Obsolete)" in out
    assert "(Obsolete)" in out, "the mandated marker must survive the rewrite"


def test_whole_table_locator_narrows_to_a_real_row_group(store):
    out, _ = _one(store, "See [MEMO-P01-859 Rev A, t:4].")
    assert "t:4:r:" in out
    locator = out.split("t:4:r:")[1].split("]")[0]
    assert store.span_at("MEMO-P01-859", "A", f"t:4:r:{locator}")


def test_empty_locator_is_demoted_to_a_navigational_mention(store):
    """`[DOC Rev X, s:]` points at no evidence, so it is not a citation."""
    out, _ = _one(store, "Per [PLN-P01-065 Rev C, s:] the plan applies.")
    assert "[PLN-P01-065 Rev C, s:]" not in out
    assert "PLN-P01-065 Rev C" in out, "the reference itself must not be lost"


def test_bare_document_mention_is_left_alone(store):
    """No locator to repair, and inventing one would fabricate evidence."""
    text = "The catalog lists [BOM-079 Rev M] as current."
    out, stats = _one(store, text)
    assert out == text
    assert stats["locator_canonicalized"] == 0


def test_unrepairable_locator_is_preserved_not_deleted(store):
    """A failure must stay visible to the grader and the reader."""
    text = "Claim [PLN-P01-061 Rev E, t:99:r:0-1] here."
    out, stats = _one(store, text)
    assert "t:99:r:0-1" in out
    assert stats["unrepairable"] == 1


def test_never_invents_a_document_or_revision(store):
    text = "Nonexistent [ZZZ-P99-001 Rev Q, s:Purpose] claim."
    out, _ = _one(store, text)
    assert "ZZZ-P99-001 Rev Q" in out
    assert "s:Purpose#0" not in out


def test_multi_locator_bracket_is_split_into_separate_citations(store):
    out, stats = _one(
        store, "Both [MEMO-P01-859 Rev A, t:4:r:13; t:4:r:14] matter.")
    assert out.count("[MEMO-P01-859 Rev A,") == 2
    assert stats["split"] == 1


def test_prose_without_citations_is_returned_unchanged(store):
    text = "No files matching that ID exist in this corpus snapshot."
    assert _one(store, text)[0] == text


def test_finalize_answer_never_raises_and_never_empties(store):
    for text in ("", "plain text", "[BROKEN Rev", "[A-1 Rev Z, s:nope#0]"):
        assert finalize_answer(text, store) is not None
    assert finalize_answer("hello", store) == "hello"


def test_every_emitted_locator_reads_back(store):
    """The whole point: after repair, a citation opens a real span."""
    import re
    text = ("A [PLN-P01-061 Rev E, s:Project Description] "
            "B [RSK-P01-010 Rev E (Obsolete), t:1:r:10] "
            "C [MEMO-P01-859 Rev A, t:4]")
    out = finalize_answer(text, store)
    cites = re.findall(r"\[([A-Z0-9-]+) Rev ([A-Z0-9.]+), ([^\]]+)\]", out)
    assert len(cites) == 3
    for doc, rev, loc in cites:
        assert store.span_at(doc, rev, loc) is not None, f"{doc}@{rev} {loc}"


def test_citation_rebinds_to_a_span_the_run_actually_read(store):
    """`t:1:r:9` written, `t:1:r:0-9` read -> cite the span that was opened."""
    observed = [("RSK-P01-010", "E", "t:1:r:0-9")]
    out, stats = normalize_answer(
        "Row [RSK-P01-010 Rev E, t:1:r:9] applies.", store, observed)
    assert "t:1:r:0-9" in out
    assert stats["rebound_to_read_span"] == 1


def test_rebinding_never_relocates_to_an_unrelated_span(store):
    """A read span that does not contain the written one is not a substitute."""
    observed = [("RSK-P01-010", "E", "t:4:r:0-9")]
    out, stats = normalize_answer(
        "Row [RSK-P01-010 Rev E, t:1:r:9] applies.", store, observed)
    assert "t:1:r:9" in out
    assert stats["rebound_to_read_span"] == 0


def test_observed_in_collects_nested_citation_records():
    from agent.citations import observed_in
    payload = {"items": [{"citation": {"doc_id": "a-1", "rev": "b",
                                       "locator": "s:X#0"}}]}
    assert observed_in(payload) == [("A-1", "B", "s:X#0")]


def test_obsolete_status_is_added_from_the_catalog(store):
    """Lifecycle status is a catalog fact, not something the model recalls."""
    out, stats = normalize_answer(
        "Row [RSK-P01-010 Rev A, t:1:r:7] applies.", store)
    assert "(Obsolete)" in out
    assert stats["obsolete_marked"] == 1


def test_existing_obsolete_marker_is_not_duplicated(store):
    out, stats = normalize_answer(
        "Row [RSK-P01-010 Rev A, t:1:r:7] (Obsolete) applies.", store)
    assert out.count("(Obsolete)") == 1


def test_current_revision_is_not_marked_obsolete(store):
    """Only a revision the catalog marks Obsolete gets the marker."""
    current = next(
        (d for d in store.docs
         if not d["empty"] and not d["duplicate_of"]
         and d["file_status"] != "obsolete"), None)
    assert current is not None
    loc = store.read(current["doc_id"], current["revision"]).get("items")
    if not loc:
        pytest.skip("no readable span on the sampled current document")
    text = f"X [{current['doc_id']} Rev {current['revision']}, {loc[0]['locator']}]"
    assert "(Obsolete)" not in normalize_answer(text, store)[0]
