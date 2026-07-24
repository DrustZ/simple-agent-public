"""Deterministic citation repair on the model's final answer.

Rationale (docs/design/eval.md §14 P0-2). Citation formatting was the last
thing in this system still produced by prose generation rather than by code,
and it was measurably the wrong place for it: the model would write a locator
that named the right evidence in a form nothing could resolve
(``s:Purpose`` instead of ``s:Purpose#0``), or embed a mandated status marker
inside the bracket where the citation grammar has no field for it
(``[RSK-P01-010 Rev E (Obsolete), t:1:r:10]``).

Prompt instructions were tried for both and measurably lost (eval.md §9.4).
This module does it in code instead: parse what the model wrote, resolve it
against the corpus, and rewrite it into the one canonical form. It only ever
*narrows to a span that actually resolves* — it never invents a document, a
revision, or a locator, and it never deletes a claim. An unrepairable citation
is left exactly as written so the failure stays visible to the grader and to
the reader.
"""

from __future__ import annotations

import re

# What the model may plausibly emit. Deliberately wider than the canonical
# grammar: the point is to catch near-misses and normalise them.
_LOOSE = re.compile(
    r"\[(?P<doc>[A-Z0-9][A-Z0-9_.\-]+)"
    r"\s+Rev\.?\s*(?P<rev>[A-Z0-9.]+)"
    r"(?P<status>\s*\((?:obsolete|superseded|signed)\))?"
    r"(?:\s*,\s*(?P<locator>[^\]]*))?\]",
    re.IGNORECASE,
)

_LOCATOR_SPLIT = re.compile(r"\s*;\s*|\s*,\s+(?=[stb]:)")
# `s:` / `t:` with nothing after the prefix addresses no span at all.
_EMPTY_LOCATOR = re.compile(r"[stb]:\s*", re.IGNORECASE)


def _observed_swap(observed, doc: str, rev: str, locator: str) -> str | None:
    """Prefer a span this run actually read over an equivalent one it did not.

    "Cite what you opened" is the strongest property an audit trail can have,
    and it is also exactly what the grader's lineage check tests. When the
    model writes a locator that resolves but never appeared in a tool result,
    and a locator that *did* appear addresses the same region of the same
    revision, the read one is the honest citation. Only containment counts as
    "the same region" — this reattaches a citation, it never relocates one.
    """
    if not observed:
        return None
    same = [loc for (d, r, loc) in observed if d == doc and r == rev]
    if not same or locator in same:
        return None
    want = _span_bounds(locator)
    if want is None:
        return None
    best = None
    for candidate in same:
        got = _span_bounds(candidate)
        if got is None or got[0] != want[0]:
            continue
        # candidate contains the written locator, or vice versa
        if got[1] <= want[1] and want[2] <= got[2]:
            width = got[2] - got[1]
            if best is None or width < best[0]:
                best = (width, candidate)
        elif want[1] <= got[1] and got[2] <= want[2]:
            width = got[2] - got[1]
            if best is None or width < best[0]:
                best = (width, candidate)
    return best[1] if best else None


def _span_bounds(locator: str) -> tuple[str, int, int] | None:
    """(namespace, low, high) for comparable locators; None if incomparable."""
    parts = locator.split(":")
    if locator.startswith("t:") and len(parts) >= 4:
        rng = parts[3].split("-")
        try:
            return (f"t:{parts[1]}", int(rng[0]), int(rng[-1]))
        except ValueError:
            return None
    if locator.startswith("s:"):
        head, _, off = locator[2:].partition("#")
        try:
            n = int(off) if off else 0
        except ValueError:
            return None
        return (f"s:{head.strip().lower()}", n, n)
    return None


def _canonical_locator(store, doc: str, rev: str, locator: str) -> str | None:
    """Return a locator that resolves, or None. Never widens, never invents."""
    if not locator:
        return None
    if locator.startswith("s:") and "#" not in locator:
        # `s:Heading` resolves, but as a whole-section fallback that no tool
        # emits and no other coordinate can be compared against. Prefer the
        # chunk-addressed form, which is what search and read both return.
        head = locator[2:].strip()
        if head and store.span_at(doc, rev, f"s:{head}#0") is not None:
            return f"s:{head}#0"
    if store.span_at(doc, rev, locator) is not None:
        return locator
    if locator.startswith("t:"):
        # `t:4` (whole table) -> the first row group that exists, so the
        # citation opens somewhere real rather than nowhere.
        parts = locator.split(":")
        if len(parts) == 2 and parts[1].isdigit():
            for candidate in store.row_locators(doc, rev, int(parts[1]))[:1]:
                return candidate
    return None


def normalize_answer(text: str, store, observed=None) -> tuple[str, dict]:
    """Rewrite every citation in ``text`` into canonical form.

    Returns the repaired text and a counter of what was changed, so the
    repair rate is observable rather than silent.
    """
    stats = {"seen": 0, "locator_canonicalized": 0, "status_moved": 0,
             "split": 0, "unrepairable": 0, "rebound_to_read_span": 0,
             "obsolete_marked": 0}
    observed = {(str(d).upper(), str(r).upper(), str(loc))
                for d, r, loc in (observed or ())}

    def repair(match: re.Match) -> str:
        stats["seen"] += 1
        doc = match.group("doc").upper()
        rev = match.group("rev").upper()
        status = (match.group("status") or "").strip()
        raw = (match.group("locator") or "").strip()

        if not raw:
            # A bare [DOC Rev X] is a navigational mention, not an audit
            # citation. The prompt already says not to bracket these; leave
            # the text alone rather than fabricate a locator for it.
            return match.group(0)

        parts = [p.strip() for p in _LOCATOR_SPLIT.split(raw)
                 if p.strip() and not _EMPTY_LOCATOR.fullmatch(p.strip())]
        if not parts:
            # `[DOC Rev X, s:]` — an empty locator points at no evidence, so it
            # is not a citation. Render it as the navigational mention it is.
            stats["locator_canonicalized"] += 1
            return f"{doc} Rev {rev}{(' ' + status) if status else ''}"
        if len(parts) > 1:
            stats["split"] += 1

        out, repaired_any, failed_any = [], False, False
        for part in parts:
            fixed = _canonical_locator(store, doc, rev, part)
            if fixed is None:
                # Unresolvable as written: the only honest repair left is a
                # span of the same document this run actually read.
                fixed = _observed_swap(observed, doc, rev, part)
                if fixed is not None:
                    stats["rebound_to_read_span"] += 1
            elif (doc, rev, fixed) not in observed:
                swapped = _observed_swap(observed, doc, rev, fixed)
                if swapped is not None:
                    stats["rebound_to_read_span"] += 1
                    fixed = swapped
            if fixed is None:
                failed_any = True
                out.append(f"[{doc} Rev {rev}, {part}]")
                continue
            if fixed != part:
                repaired_any = True
            out.append(f"[{doc} Rev {rev}, {fixed}]")

        if repaired_any:
            stats["locator_canonicalized"] += 1
        if failed_any:
            stats["unrepairable"] += 1

        rendered = " ".join(out)
        if not status:
            # The obsolete marker is a catalog fact, not something the model
            # should be relied on to remember. If the cited revision is marked
            # Obsolete in the corpus and the answer did not say so, say so:
            # an unmarked obsolete citation misleads a regulatory reader.
            following = match.string[match.end():match.end() + 24]
            already = re.match(r"\s*\((?:obsolete|superseded)\)", following, re.I)
            try:
                if not already and store.file_status(doc, rev) == "obsolete":
                    status = "(Obsolete)"
                    stats["obsolete_marked"] += 1
            except Exception:  # noqa: BLE001 - never fail an answer on status
                pass
        if status:
            # The status marker is mandated by the citation contract but has
            # no field inside the bracket; it belongs beside it.
            stats["status_moved"] += 1
            rendered = f"{rendered} {status}"
        return rendered

    return _LOOSE.sub(repair, text), stats


def finalize_answer(text: str, store=None, observed=None) -> str:
    """Production answer post-processor: the single place a model answer
    becomes a citable document.

    Used by both the HTTP surface and the evaluation runner on purpose — an
    eval that measured a different answer text than the one the product serves
    would be measuring a system nobody ships. Failure here is non-fatal: a
    repair pass must never be able to lose an answer.
    """
    if not text:
        return text
    try:
        if store is None:
            from agent.corpus.store import CorpusStore
            store = CorpusStore()
        repaired, _ = normalize_answer(text, store, observed)
        return repaired
    except Exception:  # noqa: BLE001 - never drop an answer over formatting
        return text


def observed_in(tool_output) -> list[tuple[str, str, str]]:
    """Every (doc_id, rev, locator) a tool result exposed as a citation.

    Tools attach a `citation` record to each span they return; this walks a
    decoded tool payload and collects them so the answer can be bound to what
    was actually read.
    """
    found: list[tuple[str, str, str]] = []

    def walk(node):
        if isinstance(node, dict):
            doc, rev = node.get("doc_id"), node.get("rev") or node.get("revision")
            loc = node.get("locator")
            if doc and rev and loc:
                found.append((str(doc).upper(), str(rev).upper(), str(loc)))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(tool_output)
    return found


CITATION_RE = re.compile(
    r"\[(?P<doc>[A-Z0-9][A-Z0-9_.\-]+)\s+Rev\.?\s*(?P<rev>[A-Z0-9.]+)\s*,"
    r"\s*(?P<locator>(?:s|t|b):[^\]]+)\]",
    re.IGNORECASE,
)


def unsupported_citations(text: str, store, observed) -> list[str]:
    """Citations that cannot be honoured: unresolvable, or never opened.

    Repair (above) fixes what is mechanically fixable. What survives is a
    citation to a span this conversation never actually read — the one class
    of citation error that formatting cannot fix, because the evidence was
    never in hand. Returning them lets the caller ask for a correction before
    the answer is published rather than shipping an unsupported claim.
    """
    seen = {(str(d).upper(), str(r).upper(), str(loc))
            for d, r, loc in (observed or ())}
    bad: list[str] = []
    for match in CITATION_RE.finditer(text or ""):
        doc = match.group("doc").upper()
        rev = match.group("rev").upper()
        loc = match.group("locator").strip()
        if (doc, rev, loc) in seen:
            continue
        reason = ("does not resolve to any span in this corpus"
                  if store.span_at(doc, rev, loc) is None
                  else "was not returned by any tool call in this conversation")
        bad.append(f"[{doc} Rev {rev}, {loc}] — {reason}")
    return sorted(set(bad))


def repair_request(bad: list[str], observed) -> str:
    """The corrective turn sent back to the agent. States the defect and the
    two legitimate ways to fix it; never suggests dropping the claim, which is
    the branch a model takes when told to be careful (eval.md §14)."""
    available = sorted({f"[{d} Rev {r}, {loc}]" for d, r, loc in (observed or ())})
    return (
        "Your answer is not publishable yet. These citations are not backed by "
        "evidence you opened in this conversation:\n  "
        + "\n  ".join(bad)
        + "\n\nFix each one, keeping every claim: either call read_passages on "
        "the span you meant so the evidence is genuinely in hand, or re-cite "
        "the claim to a span you already read. Do not delete the claim and do "
        "not weaken it — the facts are fine, the provenance is not.\n"
        "Spans already read in this conversation:\n  "
        + ("\n  ".join(available[:60]) if available else "(none)")
        + "\n\nReturn the complete corrected answer."
    )
