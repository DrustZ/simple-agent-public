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
