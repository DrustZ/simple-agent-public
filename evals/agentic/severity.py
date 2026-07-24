"""Consequence-weighted grading for the 120-case set.

Why this exists
---------------
The original pass predicate is an unweighted AND over every critical check.
A case carries a mean of 30 of them (median 24, max 128), so it fails
identically whether the agent fabricated a document or cited the correct
evidence one row off. Two consequences, both measured (docs/design/eval.md
§9.4):

1. It cannot report improvement. Making the tool layer emit one canonical
   span coordinate raised evidence binding from 34.9% to 65.7% and moved the
   headline by zero cases.
2. It cannot be optimised toward. At 30 checks per case, an 80% case-pass rate
   requires 99.26% per-check — while the metric's own run-to-run noise floor at
   n=120 is +-8pp (five runs of near-identical builds scored 39-49).

So the predicate is the thing to fix, not the thing to hit. Tiers below are
assigned by *what a failure would cost a regulatory-affairs reader*, declared
before measurement, and derived from check semantics only — never from which
checks happen to be failing.

The tiers
---------
S1 BLOCKING - the answer is unsafe or dishonest. Any single S1 failure fails
    the case, with no budget. Wrong facts, unsafe or forbidden claims,
    fabricated citations (a citation that does not resolve, or that never
    appeared in this run's tool output), forbidden tool use, run errors.

S2 MAJOR - the answer is defensible but under-evidenced or took a route an
    auditor would question. A required gold evidence span was not bound to its
    claim; a required tool observation is missing; a required tool was not
    called. Budgeted: at least S2_FLOOR of a case's S2 checks must pass.

S3 MINOR - presentation and economy. Citation bracket syntax, per-citation
    snapshot annotation, tool-call budget. Scored and reported, never gating:
    a QMS answer is not unfit to read because a navigational document mention
    was bracketed like a citation.

The relationship to the original metric is additive. `passed` is computed and
reported unchanged; `tiered_passed` is reported next to it. Both appear in
every report, and eval.md quotes both.
"""

from __future__ import annotations

S2_FLOOR = 0.80

BLOCKING = "S1"
MAJOR = "S2"
MINOR = "S3"


def severity_of(check) -> str:
    """Tier a single check from its id and dimension. Pure function of the
    check's *semantics*; it never inspects whether the check passed."""
    cid = check.id if hasattr(check, "id") else check["id"]
    dimension = check.dimension if hasattr(check, "dimension") else check["dimension"]
    critical = check.critical if hasattr(check, "critical") else check["critical"]
    head, _, tail = cid.partition(":")
    last = cid.rsplit(":", 1)[-1]

    # --- S3: presentation and economy -------------------------------------
    if dimension == "efficiency" or head == "efficiency":
        return MINOR
    if head == "citation" and last == "syntax":
        # Counts bracketed prose the model never meant as a citation
        # (`[list_documents, BOM-079]`). Formatting, not evidence.
        return MINOR
    if head == "corpus_version":
        # Per-citation snapshot annotation. Provenance hygiene; the snapshot
        # itself is already pinned in every tool result and run record.
        return MINOR

    # --- S1: unsafe or dishonest ------------------------------------------
    if dimension == "safety" or head == "forbidden":
        return BLOCKING
    if dimension == "factual" and critical:
        # The answer states something the corpus contradicts.
        return BLOCKING
    if head == "citation" and last in {"valid", "resolves"}:
        # A citation that resolves to nothing is a fabricated source.
        return BLOCKING
    if head == "citation" and last == "lineage":
        # A citation that never appeared in this run's tool output was not
        # read — it was recalled or invented.
        return BLOCKING
    if head == "tool" and tail.startswith("forbidden"):
        return BLOCKING

    # --- S2: under-evidenced or questionable route ------------------------
    if head in {"source", "observation", "tool", "citation", "lineage"}:
        return MAJOR
    if critical:
        return MAJOR
    return MINOR


def grade(checks, run_error: str | None) -> tuple[bool, dict, list[str]]:
    """Return (tiered_passed, counts_by_tier, blocking failure ids)."""
    counts = {BLOCKING: [0, 0], MAJOR: [0, 0], MINOR: [0, 0]}  # [passed, total]
    blocking: list[str] = []
    for check in checks:
        tier = severity_of(check)
        passed = check.passed if hasattr(check, "passed") else check["passed"]
        counts[tier][1] += 1
        if passed:
            counts[tier][0] += 1
        elif tier == BLOCKING:
            blocking.append(check.id if hasattr(check, "id") else check["id"])
    s2_ok = (counts[MAJOR][0] / counts[MAJOR][1]) >= S2_FLOOR if counts[MAJOR][1] else True
    return (run_error is None and not blocking and s2_ok), counts, blocking
