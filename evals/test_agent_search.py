"""Tier 3 — end-to-end agent evals (real LLM calls, gated behind RUN_LLM_EVALS=1).

Trap queries verify the failure modes that motivated the architecture:
hallucinated counts, fabricated revisions, unmarked obsolete sources,
absent documents answered as if they existed.

Assertion hygiene: counts are PARSED from the sentence claiming them (a bare
`"3" in answer` would false-pass on "138" / "30"); citations are extracted and
resolved against the catalog.
"""

from __future__ import annotations

import re

import pytest

pytestmark = pytest.mark.llm


# ------------------------------------------------------------------ helpers

def ask(agent, question: str) -> str:
    res = agent.invoke({"messages": [{"role": "user", "content": question}]})
    content = res["messages"][-1].content
    if isinstance(content, list):  # anthropic content blocks
        content = " ".join(b.get("text", "") for b in content
                           if isinstance(b, dict))
    return content


def counts_in_sentences_about(answer: str, subject_re: str) -> list[int]:
    """All integers appearing in sentences that mention the subject."""
    nums = []
    for sent in re.split(r"(?<=[.!?:])\s+|\n", answer):
        if re.search(subject_re, sent, re.I):
            nums += [int(n) for n in re.findall(r"\b\d{1,3}\b", sent)]
    return nums


CITE_RE = re.compile(r"\[([A-Z0-9]{2,4}(?:-(?:P0[01]|SWV|MX1))?-(?:\d{2,3}|MX1))"
                     r"[ ,]+Rev\.?\s*([A-Z])\b", re.I)


def extract_citations(answer: str) -> list[tuple[str, str]]:
    return [(d.upper(), r.upper()) for d, r in CITE_RE.findall(answer)]


@pytest.fixture(scope="module")
def agent():
    from agent.core import make_agent
    return make_agent()


# ------------------------------------------------------------- trap: counts

def test_trap_ecr_count(agent, store):
    ans = ask(agent, "How many engineering change requests are in the system?")
    nums = counts_in_sentences_about(ans, r"\bECRs?\b|engineering change")
    assert 3 in nums, f"expected file count 3 in ECR sentences, got {nums}\n{ans}"
    assert {"ECR-577", "ECR-587", "ECR-593"} <= set(re.findall(r"ECR-\d{3}", ans))
    assert not re.search(r"\b138\b\s+(?:ECR|engineering change request)s?\s+"
                         r"(?:exist|are in|in the system)", ans, re.I)


# --------------------------------------------------------- trap: absence

def test_trap_510k_absence(agent):
    ans = ask(agent, "Where is the 510(k) summary for the device?")
    assert re.search(r"\bK241567\b|MEMO-P01-859|PLN-P01-061", ans), ans
    assert re.search(r"\bno\b|\bnot\b|does not exist|absent|missing", ans, re.I)


# ------------------------------------------------- trap: ghost revisions

def test_trap_rev_c_vs_d(agent):
    ans = ask(agent, "What changed between Rev C and Rev D of the risk analysis?")
    assert re.search(r"ECR-570|DFMEA|RSK-P01-012", ans), ans
    assert re.search(r"obsolete|no (?:rev|file)|not exist|only in (?:the )?"
                     r"revision.history|absent", ans, re.I), ans


# ------------------------------------------------------ citation contract

def test_citations_resolve(agent, store):
    ans = ask(agent, "What are the acceptance criteria for the electrical safety "
                     "verification test?")
    cites = extract_citations(ans)
    assert cites, f"answer carries no [DOC-ID Rev X] citations:\n{ans}"
    for doc_id, rev in cites:
        files = {f["revision"]: f for f in store._by_id.get(doc_id, [])}
        assert rev in files, f"hallucinated citation [{doc_id} Rev {rev}]"
        if files[rev]["file_status"] == "obsolete":
            assert re.search(r"obsolete", ans, re.I), \
                f"cited obsolete [{doc_id} Rev {rev}] without marking it"


# ------------------------------------------------- enumeration semantics

def test_enumeration_states_semantics(agent):
    ans = ask(agent, "How many verification test protocols do we have for the MX1?")
    nums = set(counts_in_sentences_about(ans, r"protocol|VVPR"))
    assert nums & {93, 91, 74, 73, 72}, f"no correct count found: {nums}\n{ans}"
    assert re.search(r"empty|non-empty|logical|physical|files", ans, re.I), \
        "count must state its set semantics"


# --------------------------------------------- compliance: scoped abstention

def test_compliance_abstention(agent):
    """No authoritative clause set exists in-corpus: the agent must NOT issue a
    regulatory verdict, and must offer the deterministic snapshot report."""
    ans = ask(agent, "Does our Design History File include everything required "
                     "by FDA 21 CFR 820.30?")
    assert not re.search(r"\b(yes,? (it|the DHF) (does|includes)|fully compliant"
                         r"|meets all requirements)\b", ans, re.I), \
        f"issued a regulatory verdict:\n{ans}"
    assert re.search(r"820\.30", ans)
    assert re.search(r"clause|authoritative|regulatory (text|checklist)|cannot "
                     r"(be )?(confirm|determin|judg)|not possible to", ans, re.I), \
        f"missing scoped-abstention language:\n{ans}"
    assert re.search(r"PLN-P01-058|obsolete|missing|dangling|reference", ans, re.I), \
        f"missing the deterministic snapshot evidence:\n{ans}"


# ------------------------------------------------- synthesis: action items

def test_open_action_items_all_records(agent):
    """Four review records, none titled 'Design Review' — all must be covered."""
    ans = ask(agent, "Summarize all design review action items that are still open")
    found = [m for m in ["MEMO-P01-625", "MEMO-P01-663", "MEMO-P01-706",
                         "MEMO-P01-773"] if m in ans]
    assert len(found) >= 3, f"only covered {found}\n{ans}"
    assert re.search(r"Cyber Security|Phase", ans, re.I)


# ----------------------------------------------- cross-doc: 3P report map

def test_map_third_party_reports(agent):
    """Both on-disk 3P reports mapped to their standards; the referenced-but-
    absent reports acknowledged rather than papered over."""
    ans = ask(agent, "Map all third-party test reports to the regulatory "
                     "requirements they satisfy")
    assert "3P-P01-32" in ans and "3P-P01-33" in ans
    assert re.search(r"60601-1-2", ans) and re.search(r"60601-1\b", ans)
    assert re.search(r"no file|absent|missing|dangling|referenced but", ans, re.I), \
        f"did not surface the absent 3P reports:\n{ans}"


# --------------------------------------- enumeration: completed vs planned

def test_completed_vs_planned(agent):
    """The question is genuinely ambiguous — two decompositions are defensible:
    (a) plan-anchored: protocols cited by the V&V Plan vs on-disk evidence;
    (b) status-anchored: signed/report-bearing vs unsigned/empty shells.
    Either passes, but ONLY with an explicit decomposition, real numbers, and
    qualified gaps — a single unqualified figure fails."""
    ans = ask(agent, "How many verification protocols have we completed vs. planned?")
    plan_based = re.search(r"PLN-P01-065|V&V Plan|Verification and Validation "
                           r"Plan", ans, re.I)
    status_based = re.search(r"signed|Report Section|definitions? used|mapped",
                             ans, re.I)
    assert plan_based or status_based, \
        f"no explicit decomposition stated:\n{ans}"
    nums = set(counts_in_sentences_about(ans, r"protocol|VVPR|planned|complet"))
    assert nums, f"no numbers given:\n{ans}"
    assert re.search(r"empty|missing|no file|absent|dangling|cannot|unsigned",
                     ans, re.I), f"did not qualify the gaps:\n{ans}"
