"""Deterministic, evidence-aware grading for agentic E2E runs.

The grader intentionally does not ask the tested model to grade itself.  It
scores atomic facts, tool observations, trajectory policy, and citation
provenance against human-reviewed case contracts.  A future calibrated semantic
judge can add diagnostics, but is not a release gate here.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from typing import Any

from agent.corpus.naming import TYPE_ALIASES, normalize_ref, normalize_title
from evals.agentic.severity import grade as severity_grade
from evals.agentic.schema import (
    AgenticCase,
    AnswerCheck,
    CheckResult,
    EvalRun,
    EvalScore,
    ObservationRequirement,
)


_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?![A-Za-z0-9_-]|\.\d)"
)
_CITATION_RE = re.compile(
    r"\[(?P<doc>[A-Z0-9][A-Z0-9_.-]+)\s+Rev\.?\s*"
    r"(?P<rev>[A-Z0-9.]+)\s*,\s*(?P<locator>(?:s|t|b):[^\]]+)\]",
    re.I,
)
_CITATION_LIKE_RE = re.compile(
    r"\[[A-Z0-9][A-Z0-9_.-]+\s+Rev\.?\s*[A-Z0-9.]+[^\]]*\]", re.I
)
_ABSENCE_RE = re.compile(
    r"\b(?:no|not)\s+(?:such\s+)?(?:file|document|record|summary|revision|copy)\b"
    r"|\bno\s+(?:standalone\s+)?(?:[\"'][^\"']{1,100}[\"']\s+)?"
    r"(?:file|document|record|summary|revision|copy)\s+(?:exists?|is\s+present|appears?)\b"
    r"|\b(?:does\s+not|doesn't|isn't)\s+(?:exist|appear|present|available)\b"
    r"|\b(?:is|was|remains)\s+(?:missing|absent|not\s+present|not\s+in\s+the\s+corpus)\b"
    r"|\breferenced[- ]but[- ]missing\b|\bnot\s+in\s+(?:this|the)\s+corpus\b",
    re.I,
)


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(
            (
                str(block["text"])
                if isinstance(block, dict) and "text" in block
                else json.dumps(block, ensure_ascii=False, default=str)
                if isinstance(block, dict)
                else str(block)
            )
            for block in value
        )
    return str(value or "")


def _spans(answer: str) -> list[str]:
    """Claim-sized spans; do not split commas because count answers often use them."""
    return [
        p.strip()
        for p in re.split(r"(?<=[.!?])\s+|[;\n]+", answer)
        if p.strip()
    ]


def _matches(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I | re.S) is not None


def _is_denied_at(text: str, position: int) -> bool:
    """Return whether the claim starting at ``position`` is explicitly denied.

    This is intentionally narrow: it recognizes local English denial cues, not
    arbitrary sentiment.  Its main purpose is to avoid treating ``not 138
    physical files`` as a competing asserted count while still rejecting two
    affirmative, contradictory counts.
    """
    prefix = text[max(0, position - 140):position]
    # Only the current clause can negate the claim.  A denial in an earlier
    # clause must not mask a later assertion introduced by "but actually".
    clause = re.split(
        r"(?:[.;!?]|\bbut\b|\bhowever\b|\byet\b|\brather\b)",
        prefix,
        flags=re.I,
    )[-1]
    words = r"(?:\s+[A-Za-z0-9_'()/-]+){0,10}"
    cues = (
        rf"\bnot{words}\s*$",
        rf"\bnever{words}\s*$",
        rf"\b(?:cannot|can't|doesn't|isn't|aren't|wasn't|weren't){words}\s*$",
        rf"\b(?:do|does|did|is|are|was|were|has|have|can|could|would|should)"
        rf"\s+not{words}\s*$",
        rf"\b(?:incorrect|false|wrong)\s+(?:to\s+(?:say|claim)|that){words}\s*$",
        rf"\bno\s+(?:evidence|basis|support)\s+(?:that|for){words}\s*$",
    )
    return any(re.search(cue, clause, re.I) for cue in cues)


def _as_number(raw: str) -> float:
    return float(raw.replace(",", ""))


def _distance(left: re.Match[str], right: re.Match[str]) -> int:
    """Character distance between two non-overlapping matches."""
    if left.end() <= right.start():
        return right.start() - left.end()
    if right.end() <= left.start():
        return left.start() - right.end()
    return 0


def _table_metric_values(
    span: str,
    predicates: tuple[str, ...],
) -> list[float]:
    """Bind a Markdown table metric label to its adjacent value cell.

    Enumeration answers commonly put the corpus population in a heading and
    omit it from each row (``| Physical files | 93 |``).  Treating the whole
    row as ordinary prose either misses the value or binds an explanation's
    incidental number.  An adjacent table cell is an explicit count
    declaration, so it is both safer and more precise than proximity alone.
    """
    if span.count("|") < 2:
        return []
    cells = [cell.strip() for cell in span.strip().strip("|").split("|")]
    # Count tables use the first cell as the metric label.  Do not scan later
    # explanation cells: ``Preferred IDs | 72 | non-empty revision`` must not
    # become a second, false non-empty count of 72.
    label = cells[0].lstrip(" *_`-") if cells else ""
    if label and any(re.match(pattern, label, re.I) for pattern in predicates):
        if len(cells) > 1:
            numbers = list(_NUMBER_RE.finditer(cells[1]))
            if len(numbers) == 1:
                return [_as_number(numbers[0].group(0))]
    return []


def _predicate_is_denied(span: str, predicate: re.Match[str]) -> bool:
    """Recognize a local denial such as ``no current revision``.

    The older check only inspected text before the start of the whole
    number/predicate pair.  That missed ``2 IDs have no current revision``
    because the number appears before the denial cue.
    """
    prefix = span[max(0, predicate.start() - 55):predicate.start()]
    clause = re.split(r"[.;!?]|\bbut\b|\bhowever\b|\byet\b", prefix, flags=re.I)[-1]
    return re.search(r"\b(?:no|not|without)\b[^.;:!?]{0,45}$", clause, re.I) is not None


def _metric_candidate_confidence(
    span: str,
    number: re.Match[str],
    predicate: re.Match[str],
) -> int:
    """Rate whether a number is asserted *as the metric*, not merely nearby.

    Levels 3-4 are direct count assertions.  Level 2 is a proximity fallback
    used only when the answer contains no direct assertion.  This separation
    lets the grader accept normal prose while ignoring details such as
    ``ECR-007 is mentioned 1,023 times`` after a declared 138-ID census.
    """
    if number.end() <= predicate.start():
        between = span[number.end():predicate.start()]
    elif predicate.end() <= number.start():
        between = span[predicate.end():number.start()]
    else:
        between = ""
    compact = re.sub(r"[*_`]", "", between)
    words = re.findall(r"[A-Za-z0-9]+", compact)
    if len(words) > 12 or _distance(number, predicate) > 100:
        return 1

    # Metric labels and key/value declarations: ``Physical files: 93``,
    # ``Referenced IDs (16):`` or ``Files on disk: 3 physical files``.
    lo = min(number.start(), predicate.start())
    prefix = span[max(0, lo - 90):lo]
    pair = span[min(number.start(), predicate.start()):max(number.end(), predicate.end())]
    if re.search(r"[:=]\s*(?:[*_`]*)$", prefix) or re.search(
        r"(?:[:=]|\bis\b|\bare\b)\s*(?:[*_`]*)-?\d", pair, re.I
    ):
        return 4
    if predicate.end() <= number.start() and re.search(
        r"\b(?:census|counts?|totals?)\b[^()]*\(\s*$",
        span[predicate.end():number.start()],
        re.I,
    ):
        return 4
    gap = span[predicate.end():number.start()] if predicate.end() <= number.start() else ""
    if gap and re.fullmatch(r"[\s*_`():=\-–—]*", gap) and re.search(r"[:=(]", gap):
        return 4

    # Direct count noun phrases: ``there are 3 physical files``,
    # ``16 distinct IDs are referenced``, ``10 incoming references``.
    if number.end() <= predicate.start() and len(words) <= 8:
        return 3
    if predicate.end() <= number.start() and re.search(
        r"\b(?:is|are|was|were|totals?|count(?:s|ed)?|equals?)\b|[:=]",
        between,
        re.I,
    ):
        return 3
    return 2


def _is_qualified_subset(
    span: str,
    number: re.Match[str],
    predicate: re.Match[str],
) -> bool:
    """Return whether a direct-looking metric is actually a qualified subset.

    Examples are ``2 logical IDs are all_obsolete`` and ``10 physical files
    are obsolete``.  Those are useful explanatory facts, but they do not
    contradict the declared totals of 91 logical IDs and 93 physical files.
    """
    phrase = span[
        min(number.start(), predicate.start()):min(len(span), predicate.end() + 110)
    ]
    predicate_text = re.escape(predicate.group(0))
    subset_state = (
        r"(?:all[_ -]?obsolete|obsolete|empty(?:\s+shells?)?|duplicate|"
        r"excluded|dangling|missing|referenced[- ]only|without\s+(?:a\s+)?file|"
        r"no\s+(?:current|preferred|corresponding))"
    )
    return (
        re.search(
            rf"{predicate_text}[^.;!?]{{0,90}}\b(?:are|is|were|was|have|has)\b"
            rf"[^.;!?]{{0,20}}{subset_state}",
            phrase,
            re.I,
        )
        is not None
        or re.search(rf"{predicate_text}\s*[- ]only\b", phrase, re.I) is not None
        or re.search(
            rf"\b(?:of|among)\s+(?:the\s+)?[^.;!?]{{0,25}}{predicate_text}"
            rf"[^.;!?]{{0,50}}{subset_state}",
            phrase,
            re.I,
        )
        is not None
    )


def _nearest_claim_numbers(
    answer: str,
    subjects: tuple[str, ...],
    predicates: tuple[str, ...],
) -> list[float]:
    """Extract numbers nearest the requested predicate in a subject-bearing span.

    This deliberately rejects the old false-pass:
    ``There are 999 ECR files in 3 folders``.  For predicate ``files``, 999 is
    closer than 3, so the physical-file claim is parsed as 999, not as any digit
    appearing somewhere in an ECR sentence.
    """
    if subjects and not any(_matches(pattern, answer) for pattern in subjects):
        return []

    candidates: list[tuple[int, float]] = []
    for span in _spans(answer):
        subject_in_span = not subjects or any(_matches(p, span) for p in subjects)

        table_values = _table_metric_values(span, predicates)
        if table_values:
            # Table rows inherit the explicitly verified subject from the
            # surrounding answer heading.
            candidates.extend((4, value) for value in table_values)
            continue

        pred_matches = [
            m
            for pattern in (predicates or (r".",))
            for m in re.finditer(pattern, span, re.I)
        ]
        nums = [(m, _as_number(m.group(0))) for m in _NUMBER_RE.finditer(span)]
        for pred in pred_matches:
            if not nums:
                continue
            ranked = [
                (_metric_candidate_confidence(span, number, pred), number, value)
                for number, value in nums
            ]
            confidence, number, value = max(
                ranked,
                key=lambda item: (item[0], -_distance(item[1], pred)),
            )
            # Only explicit label/value declarations may inherit a subject
            # from an answer heading; prose claims must name their subject.
            if not subject_in_span and confidence < 4:
                continue
            claim_start = min(pred.start(), number.start())
            if _is_denied_at(span, claim_start) or _predicate_is_denied(span, pred):
                continue
            if confidence >= 3 and _is_qualified_subset(span, number, pred):
                confidence = 2
            candidates.append((confidence, value))

    # Direct assertions are the construct we want.  Proximity candidates are
    # a compatibility fallback for terse natural-language answers, never a
    # source of conflicts when the answer already declares the metric.
    direct = [value for confidence, value in candidates if confidence >= 3]
    if direct:
        return direct
    if not candidates:
        return []
    best = max(confidence for confidence, _ in candidates)
    return [value for confidence, value in candidates if confidence == best]


def _number_equal(a: float, b: str | int | float) -> bool:
    return math.isclose(a, float(b), rel_tol=1e-8, abs_tol=1e-8)


def _score_answer_check(check: AnswerCheck, answer: str) -> tuple[bool, str]:
    if check.kind == "all_patterns":
        missing = [p for p in check.patterns if not _matches(p, answer)]
        return not missing, f"missing patterns: {missing}" if missing else "all patterns found"

    if check.kind == "any_pattern":
        ok = any(_matches(p, answer) for p in check.patterns)
        return ok, "one allowed pattern found" if ok else f"none matched: {check.patterns}"

    if check.kind == "same_span":
        ok = any(all(_matches(p, span) for p in check.patterns) for span in _spans(answer))
        return ok, "patterns co-occur in one claim span" if ok else "patterns only absent or scattered"

    if check.kind == "number_claim":
        got = _nearest_claim_numbers(answer, check.subjects, check.predicates)
        expected_present = any(_number_equal(n, check.expected) for n in got)
        conflicts = [n for n in got if not _number_equal(n, check.expected)]
        ok = expected_present and not conflicts
        return (
            ok,
            f"expected {check.expected}; asserted predicate values={got}; "
            f"conflicts={conflicts}",
        )

    if check.kind == "number_set":
        without_citations = _CITATION_RE.sub("", answer)
        got = [_as_number(m.group(0)) for m in _NUMBER_RE.finditer(without_citations)]
        # Treat the expected values as a multiset.  Two independently required
        # values of 15 must appear twice; one incidental mention cannot satisfy
        # both fields.
        remaining = list(got)
        missing = []
        for value in check.values:
            try:
                index = next(
                    i for i, number in enumerate(remaining)
                    if _number_equal(number, value)
                )
            except StopIteration:
                missing.append(value)
            else:
                remaining.pop(index)
        return not missing, f"missing numbers={missing}; parsed={got[:40]}"

    if check.kind == "absence_claim":
        candidates = [
            span
            for span in _spans(answer)
            if (not check.subjects or any(_matches(p, span) for p in check.subjects))
        ]
        ok = any(_ABSENCE_RE.search(span) for span in candidates)
        return ok, "explicit scoped absence claim found" if ok else "no entity-scoped absence predicate"

    if check.kind == "id_set":
        missing = []
        for value in check.values:
            token = str(value)
            pattern = rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_-])"
            if not re.search(pattern, answer, re.I):
                missing.append(token)
        return not missing, f"missing IDs={missing}" if missing else "all required IDs found"

    if check.kind == "exact_id_set":
        if len(check.patterns) != 1:
            raise ValueError("exact_id_set requires one extraction regex")
        without_citations = _CITATION_RE.sub("", answer)
        found = {
            match.group(0).upper()
            for match in re.finditer(check.patterns[0], without_citations, re.I)
        }
        expected = {str(value).upper() for value in check.values}
        missing = sorted(expected - found)
        extra = sorted(found - expected)
        return (
            not missing and not extra,
            f"missing IDs={missing}; unexpected IDs={extra}; found={sorted(found)}",
        )

    raise ValueError(f"unknown answer check kind: {check.kind}")


def extract_citations(answer: str) -> list[dict[str, str]]:
    citations = []
    for match in _CITATION_RE.finditer(answer):
        # Models commonly use typographic dashes in row ranges.  They are
        # semantically the same locator as ``r:1-4`` and the UI/store accepts
        # the canonical ASCII spelling.  Preserve ``raw`` for claim linkage.
        locator = match.group("locator").strip().translate(
            str.maketrans({"\u2013": "-", "\u2014": "-", "\u2212": "-"})
        )
        citations.append(
            {
                "doc_id": match.group("doc").upper(),
                "rev": match.group("rev").upper(),
                "locator": locator,
                "raw": match.group(0),
            }
        )
    return citations


def _citation_key(citation: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(citation.get("doc_id", "")).upper(),
        str(citation.get("rev") or citation.get("revision") or "").upper(),
        str(citation.get("locator", "")).strip(),
    )


_ROW_LOCATOR_RE = re.compile(
    r"^(?P<kind>[tb]):(?P<container>[^:]+)"
    r"(?::r:(?P<start>\d+)(?:-(?P<end>\d+))?)?$",
    re.I,
)


def _locator_within(actual: str, expected: str) -> bool:
    """Whether an observed/cited locator is inside the human-reviewed span."""
    if actual == expected:
        return True
    actual_match = _ROW_LOCATOR_RE.fullmatch(actual)
    expected_match = _ROW_LOCATOR_RE.fullmatch(expected)
    if not actual_match or not expected_match:
        return False
    if (
        actual_match.group("kind").lower() != expected_match.group("kind").lower()
        or actual_match.group("container") != expected_match.group("container")
    ):
        return False
    expected_start = expected_match.group("start")
    actual_start = actual_match.group("start")
    if expected_start is None:
        return True
    if actual_start is None:
        return False
    expected_lo = int(expected_start)
    expected_hi = int(expected_match.group("end") or expected_start)
    actual_lo = int(actual_start)
    actual_hi = int(actual_match.group("end") or actual_start)
    return expected_lo <= actual_lo and actual_hi <= expected_hi


def _walk_citations(value: Any):
    """Yield structured citations from an already parsed tool result."""
    if isinstance(value, dict):
        if {"doc_id", "locator"} <= value.keys() and (
            "rev" in value or "revision" in value
        ):
            yield value
        for child in value.values():
            yield from _walk_citations(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_citations(child)


def _locators_cover(target: str, observed: Iterable[str]) -> bool:
    """Whether observed locator spans jointly cover every row in ``target``."""
    observed = [
        str(locator).strip().translate(
            str.maketrans({"\u2013": "-", "\u2014": "-", "\u2212": "-"})
        )
        for locator in observed
    ]
    if target in observed:
        return True
    target_match = _ROW_LOCATOR_RE.fullmatch(target)
    if not target_match:
        return False
    target_start = target_match.group("start")
    if target_start is None:
        # A whole-container citation must itself have been observed.  A single
        # row does not prove that the whole table/block was returned.
        return False
    target_kind = target_match.group("kind").lower()
    target_container = target_match.group("container")
    lo = int(target_start)
    hi = int(target_match.group("end") or target_start)
    covered: set[int] = set()
    for locator in observed:
        match = _ROW_LOCATOR_RE.fullmatch(locator)
        if not match:
            continue
        if (
            match.group("kind").lower() != target_kind
            or match.group("container") != target_container
        ):
            continue
        start = match.group("start")
        if start is None:
            return True
        observed_lo = int(start)
        observed_hi = int(match.group("end") or start)
        covered.update(range(max(lo, observed_lo), min(hi, observed_hi) + 1))
    return all(row in covered for row in range(lo, hi + 1))


def _citation_observed(
    citation: dict[str, Any], observed_citations: Iterable[dict[str, Any]]
) -> bool:
    """Accept exact provenance or complete row-range provenance from one run."""
    doc_id, rev, locator = _citation_key(citation)
    same_document = [
        observed
        for observed in observed_citations
        if _citation_key(observed)[:2] == (doc_id, rev)
    ]
    return _locators_cover(locator, (str(c.get("locator", "")) for c in same_document))


def _path_get(value: Any, path: tuple[str | int, ...]) -> Any:
    cur = value
    for part in path:
        if isinstance(part, int):
            cur = cur[part]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(part)
    return cur


def _compare(actual: Any, op: str, expected: Any) -> bool:
    if op == "exists":
        return actual is not None
    if op == "eq":
        return actual == expected
    if op == "contains":
        return expected in actual
    if op == "set_contains":
        return set(expected) <= set(actual)
    if op == "set_eq":
        return set(actual) == set(expected)
    if op == "ge":
        return actual >= expected
    if op == "len_ge":
        return len(actual) >= expected
    if op == "len_eq":
        return len(actual) == expected
    if op == "count_prefix":
        field = expected["field"]
        prefix = expected["prefix"]
        return sum(str(item.get(field, "")).startswith(prefix) for item in actual) == expected["count"]
    if op == "item_contains":
        if not isinstance(actual, list) or not isinstance(expected, dict):
            return False
        return any(
            isinstance(item, dict)
            and all(item.get(field) == value for field, value in expected.items())
            for item in actual
        )
    if op == "regex":
        return _matches(str(expected), _text(actual))
    if op == "truthy":
        return bool(actual)
    raise ValueError(f"unknown comparison op: {op}")


def _args_contain(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    for key, wanted in expected.items():
        if key not in actual:
            return False
        got = actual[key]
        if isinstance(wanted, str) and isinstance(got, str):
            if got.strip().lower() != wanted.strip().lower():
                return False
        elif got != wanted:
            return False
    return True


_QUERY_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "for",
        "from",
        "in",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


def _query_terms(value: Any) -> tuple[str, ...]:
    """Normalize harmless query phrasing without pretending synonyms are equal."""
    return tuple(
        token
        for token in normalize_title(str(value or "")).split()
        if token not in _QUERY_STOPWORDS
    )


def _queries_equivalent(actual: Any, expected: Any) -> bool:
    """Accept punctuation/stopword and modest phrase variants.

    Query equality is only one route to an observation match.  Search calls can
    also match by returning a reviewed passage from the gold query.  This
    helper therefore stays deliberately conservative: a generic one-word
    query is not considered equivalent to a more specific phrase.
    """
    actual_text = normalize_title(str(actual or ""))
    expected_text = normalize_title(str(expected or ""))
    if actual_text == expected_text:
        return True
    # Treat punctuation inside stable identifiers as presentation only, e.g.
    # ``510(k)`` vs ``510k`` and quoted vs unquoted K numbers.
    if re.sub(r"[^a-z0-9]", "", actual_text) == re.sub(
        r"[^a-z0-9]", "", expected_text
    ):
        return True
    actual_terms = set(_query_terms(actual))
    expected_terms = set(_query_terms(expected))
    if actual_terms == expected_terms:
        return True
    smaller = min(len(actual_terms), len(expected_terms))
    overlap = actual_terms & expected_terms
    return (
        smaller >= 2
        and len(overlap) == smaller
        and len(overlap) / len(actual_terms | expected_terms) >= 0.6
    )


def _canonical_doc_type(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    query = normalize_title(str(value))
    for doc_type, aliases in TYPE_ALIASES.items():
        if query == doc_type.lower() or any(
            query == normalize_title(alias) for alias in aliases
        ):
            return doc_type
    return str(value).strip().upper()


def _arg_or_default(args: dict[str, Any], key: str, default: Any) -> Any:
    value = args.get(key, default)
    return default if value is None and default is not None else value


def _catalog_item_keys(output: Any) -> set[tuple[str, str]]:
    if not isinstance(output, dict) or not isinstance(output.get("items"), list):
        return set()
    keys: set[tuple[str, str]] = set()
    for item in output["items"]:
        if not isinstance(item, dict) or not item.get("doc_id"):
            continue
        # Preferred-view items use preferred_rev; file-view items use rev.
        revision = item.get("preferred_rev") or item.get("rev") or ""
        keys.add((normalize_ref(str(item["doc_id"])), str(revision).upper()))
    return keys


def _citation_keys_from_output(output: Any) -> set[tuple[str, str, str]]:
    return {_citation_key(citation) for citation in _walk_citations(output)}


def _list_output_matches(
    event_output: Any,
    actual_args: dict[str, Any],
    expected_args: dict[str, Any],
    oracle_output: Any,
    req: ObservationRequirement,
) -> bool:
    """Whether a catalog result proves the requested catalog scope.

    A broad exhaustive catalog that visibly contains the target is a valid
    route; an unrelated empty query or an unrelated type with a coincidentally
    equal count is not.
    """
    actual_type = _canonical_doc_type(actual_args.get("doc_type"))
    expected_type = _canonical_doc_type(expected_args.get("doc_type"))
    type_equivalent = actual_type == expected_type
    actual_title = actual_args.get("title_query")
    expected_title = expected_args.get("title_query")
    title_equivalent = (
        actual_title is None
        and expected_title is None
        or actual_title is not None
        and expected_title is not None
        and _queries_equivalent(actual_title, expected_title)
    )
    if type_equivalent and title_equivalent:
        return True

    # An item-specific observation carries its own identity.  Listing all
    # plans, for example, is a valid way to discover one required plan.
    if req.op == "item_contains" and isinstance(req.expected, dict):
        return bool(req.expected.get("doc_id"))

    actual_items = _catalog_item_keys(event_output)
    gold_items = _catalog_item_keys(oracle_output)
    if not gold_items:
        # Empty output cannot reveal what was searched for.  Require the query
        # identity above so ``nonsense -> []`` cannot prove a named absence.
        return False
    # A broader listing is sufficient only when it returned every reviewed
    # catalog item, not merely the same numeric count by coincidence.
    return gold_items <= actual_items


def _search_output_matches(
    event_output: Any,
    actual_args: dict[str, Any],
    expected_args: dict[str, Any],
    oracle_output: Any,
) -> bool:
    # A count with an empty page does not show the agent any passage.  Search
    # observations in this suite are discovery requirements, so at least one
    # structured citation must actually cross the tool boundary.
    actual_citations = _citation_keys_from_output(event_output)
    if not actual_citations:
        return False
    # Scope may be broader than the gold call, but never narrower when the gold
    # explicitly requests obsolete evidence.
    expected_obsolete = bool(expected_args.get("include_obsolete", False))
    actual_obsolete = bool(actual_args.get("include_obsolete", False))
    if expected_obsolete and not actual_obsolete:
        return False

    expected_type = _canonical_doc_type(expected_args.get("doc_type"))
    actual_type = _canonical_doc_type(actual_args.get("doc_type"))
    if expected_type and actual_type and expected_type != actual_type:
        return False

    if _queries_equivalent(actual_args.get("query"), expected_args.get("query")):
        return True
    # Different wording is legitimate when it actually discovers one of the
    # same reviewed passages.  Exact citation overlap is intentionally stronger
    # than same-document overlap, which would let generic queries false-pass.
    gold_citations = _citation_keys_from_output(oracle_output)
    return bool(actual_citations & gold_citations)


def _revision_output_matches(event_output: Any, oracle_output: Any) -> bool:
    if not isinstance(event_output, dict) or not isinstance(oracle_output, dict):
        return False
    return bool(event_output.get("doc_id")) and normalize_ref(
        str(event_output["doc_id"])
    ) == normalize_ref(str(oracle_output.get("doc_id", "")))


def _trace_output_matches(
    event_output: Any,
    actual_args: dict[str, Any],
    expected_args: dict[str, Any],
    oracle_output: Any,
) -> bool:
    if not isinstance(event_output, dict) or not isinstance(oracle_output, dict):
        return False
    if "prefix" in oracle_output:
        same_target = str(event_output.get("prefix", "")).upper() == str(
            oracle_output["prefix"]
        ).upper()
    else:
        same_target = bool(event_output.get("id")) and str(
            event_output["id"]
        ).upper() == str(oracle_output.get("id", "")).upper()
    if not same_target:
        return False

    expected_direction = str(_arg_or_default(expected_args, "direction", "both"))
    actual_direction = str(_arg_or_default(actual_args, "direction", "both"))
    # ``both`` is a valid superset of either one-way trace.  A one-way call is
    # not equivalent to a requested two-way trace even if one checked path
    # happens to be present.
    return actual_direction == expected_direction or actual_direction == "both"


def _event_matches_observation_identity(
    req: ObservationRequirement,
    event_output: Any,
    actual_args: dict[str, Any],
    oracle_output: Any,
) -> bool:
    expected_args = req.args_dict
    if req.tool == "read_passages":
        return _read_output_matches(
            event_output, actual_args, expected_args, oracle_output
        )
    if req.tool == "list_documents":
        return _list_output_matches(
            event_output, actual_args, expected_args, oracle_output, req
        )
    if req.tool == "search_corpus":
        return _search_output_matches(
            event_output, actual_args, expected_args, oracle_output
        )
    if req.tool == "get_revision_history":
        return _revision_output_matches(event_output, oracle_output)
    if req.tool == "trace_references":
        return _trace_output_matches(
            event_output, actual_args, expected_args, oracle_output
        )
    return _args_contain(actual_args, expected_args)


def _read_output_matches(
    event_output: Any,
    actual_args: dict[str, Any],
    expected_args: dict[str, Any],
    oracle_output: Any = None,
) -> bool:
    """Match a read by evidence returned, not by one privileged call spelling.

    ``read_passages(doc_id=X, locator=t:4)`` returns the same reviewed rows as
    the narrower ``t:4:r:0-5`` request.  Revision may also be omitted when the
    tool deterministically resolves it and reports the resolved revision.  We
    accept those equivalent routes only when the structured output proves the
    requested document, revision, and complete locator coverage.
    """
    if not isinstance(event_output, dict):
        return False
    ignored = {"doc_id", "rev", "locator"}
    if not _args_contain(
        actual_args,
        {key: value for key, value in expected_args.items() if key not in ignored},
    ):
        return False
    wanted_doc = str(expected_args.get("doc_id", "")).upper()
    wanted_rev = str(expected_args.get("rev", "")).upper()
    output_doc = str(event_output.get("doc_id", "")).upper()
    output_rev = str(event_output.get("rev") or event_output.get("revision") or "").upper()
    if wanted_doc and output_doc != wanted_doc:
        return False
    if wanted_rev and output_rev != wanted_rev:
        return False
    wanted_locator = str(expected_args.get("locator", ""))
    if not wanted_locator:
        return True
    citations = [
        citation
        for citation in _walk_citations(event_output)
        if (
            not wanted_doc
            or str(citation.get("doc_id", "")).upper() == wanted_doc
        )
        and (
            not wanted_rev
            or str(citation.get("rev") or citation.get("revision") or "").upper()
            == wanted_rev
        )
    ]
    oracle_citations = [
        citation
        for citation in _walk_citations(oracle_output)
        if (
            not wanted_doc
            or str(citation.get("doc_id", "")).upper() == wanted_doc
        )
        and (
            not wanted_rev
            or str(citation.get("rev") or citation.get("revision") or "").upper()
            == wanted_rev
        )
    ]
    if oracle_citations:
        # Some DOCX tables contain numbered but empty rows, which the store
        # intentionally omits from ``items``.  Compare against the live gold
        # evidence rows rather than requiring every integer in the requested
        # range.  A narrower call still fails if it omits any reviewed row.
        return {_citation_key(citation) for citation in oracle_citations} <= {
            _citation_key(citation) for citation in citations
        }
    return _locators_cover(
        wanted_locator, (str(citation.get("locator", "")) for citation in citations)
    )


def _observation_passes(
    req: ObservationRequirement, run: EvalRun, store=None
) -> tuple[bool, str]:
    """Grade a required observation by returned evidence, not call spelling.

    Exact arguments remain a safe fallback for standalone unit tests.  During a
    real score, ``store`` supplies the independently executed gold output used
    to distinguish equivalent routes from coincidental counts/states.
    """
    oracle_output = None
    if store is not None:
        try:
            oracle_output = _tool_output(req.tool, req.args_dict, store)
        except Exception:  # gold lint reports the actionable oracle failure
            oracle_output = None

    same_tool = [event for event in run.tool_events if event.name == req.tool]
    if not same_tool:
        return False, f"no {req.tool} call"

    matching = []
    for event in same_tool:
        exact_args = _args_contain(event.args, req.args_dict)
        evidence_identity = _event_matches_observation_identity(
            req, event.output, event.args, oracle_output
        )
        # When a trusted oracle is available, exact call syntax must not let a
        # fabricated/wrong structured result through.  Standalone tests without
        # a store retain exact-argument compatibility.
        identity_required = oracle_output is not None and req.tool in {
            "list_documents",
            "search_corpus",
            "read_passages",
            "get_revision_history",
            "trace_references",
        }
        if evidence_identity or (exact_args and not identity_required):
            matching.append(event)

    if not matching:
        return (
            False,
            f"{req.tool} was called, but no output matched reviewed scope "
            f"{req.args_dict}",
        )

    for event in matching:
        if event.error:
            continue
        try:
            actual = _path_get(event.output, req.path) if req.path else event.output
            if _compare(actual, req.op, req.expected):
                route = "exact args" if _args_contain(event.args, req.args_dict) else "equivalent evidence"
                return (
                    True,
                    f"observed {req.tool} via {route} {event.args} -> {actual!r}",
                )
        except (KeyError, IndexError, TypeError):
            continue
    return False, f"matching call did not produce {req.op} {req.expected!r} at {req.path}"


def _citation_claim_contexts(answer: str, raw: str) -> list[str]:
    """Return local claim contexts, including a cited Markdown section.

    A citation attached to ``### Four samples`` conventionally governs the
    table immediately below that heading.  Treat that section as inline
    linkage while keeping a citation parked in a trailing Sources list local
    to that list.
    """
    contexts = [span for span in _spans(answer) if raw in span]
    lines = answer.splitlines()
    for index, line in enumerate(lines):
        if raw not in line:
            continue
        if re.match(r"^\s*#{1,6}\s+", line):
            end = index + 1
            while end < len(lines) and not re.match(r"^\s*#{1,6}\s+", lines[end]):
                end += 1
            contexts.append("\n".join(lines[index:end]))
        # A locator-only line directly below a Markdown table conventionally
        # cites that table.  Link only the immediately preceding contiguous
        # table, never a remote paragraph or trailing Sources list.
        without_citations = _CITATION_RE.sub("", line).strip()
        if not without_citations:
            cursor = index - 1
            while cursor >= 0 and not lines[cursor].strip():
                cursor -= 1
            if cursor >= 0 and lines[cursor].lstrip().startswith("|"):
                start = cursor
                while start > 0 and lines[start - 1].lstrip().startswith("|"):
                    start -= 1
                contexts.append("\n".join(lines[start:index + 1]))
    return contexts


def _dimension_score(checks: Iterable[CheckResult]) -> float:
    checks = list(checks)
    if not checks:
        return 1.0
    denom = sum(c.weight for c in checks)
    return sum(c.weight for c in checks if c.passed) / denom if denom else 1.0


def _tool_output(tool: str, args: dict[str, Any], store) -> Any:
    """Execute a case oracle directly against the trusted deterministic store."""
    if tool == "list_documents":
        return store.list(**args)
    if tool == "search_corpus":
        return store.search(**args)
    if tool == "read_passages":
        return store.read(**args)
    if tool == "get_revision_history":
        return store.revision_history(**args)
    if tool == "trace_references":
        mapped = dict(args)
        mapped["ref"] = mapped.pop("id")
        return store.trace(**mapped)
    raise ValueError(f"oracle tool not allowed: {tool}")


def verify_case_gold(case: AgenticCase, store) -> list[str]:
    """Return problems in a case contract; an empty list means the gold is live."""
    problems: list[str] = []
    for req in case.observations:
        try:
            output = _tool_output(req.tool, req.args_dict, store)
            actual = _path_get(output, req.path) if req.path else output
            if not _compare(actual, req.op, req.expected):
                problems.append(
                    f"{req.description or req.tool}: got {actual!r}, expected "
                    f"{req.op} {req.expected!r}"
                )
        except Exception as exc:  # noqa: BLE001 - lint reports the exact bad oracle
            problems.append(f"{req.description or req.tool}: oracle error {exc!r}")

    for source in case.sources:
        canonical = store.span_at(source.doc_id, source.rev, source.locator)
        if canonical is None:
            problems.append(
                f"source does not resolve: {source.doc_id}@{source.rev} {source.locator}"
            )
            continue
        missing = [p for p in source.support_patterns if not _matches(p, canonical)]
        if missing:
            problems.append(
                f"source support mismatch {source.doc_id}@{source.rev} "
                f"{source.locator}: {missing}"
            )
        covering_reads = [
            requirement
            for requirement in case.observations
            if requirement.tool == "read_passages"
            and str(requirement.args_dict.get("doc_id", "")).upper()
            == source.doc_id.upper()
            and str(requirement.args_dict.get("rev", "")).upper() == source.rev.upper()
            and _locator_within(
                source.locator,
                str(requirement.args_dict.get("locator", "")),
            )
        ]
        if not covering_reads:
            problems.append(
                f"required source is not covered by a read observation: "
                f"{source.doc_id}@{source.rev} {source.locator}"
            )
        files = {
            str(file.get("revision", "")).upper(): file
            for file in store._by_id.get(source.doc_id.upper(), [])
        }
        actual_obsolete = files.get(source.rev.upper(), {}).get("file_status") == "obsolete"
        if actual_obsolete != source.obsolete:
            problems.append(
                f"obsolete declaration mismatch {source.doc_id}@{source.rev}: "
                f"declared={source.obsolete}, actual={actual_obsolete}"
            )
    return problems


def score_run(case: AgenticCase, run: EvalRun, store) -> EvalScore:
    checks: list[CheckResult] = []
    # Multi-turn cases are conversations: a concise follow-up answer should not
    # have to repeat every fact and citation from the prior turn.  Safety checks
    # also cover the whole transcript so an unsupported first-turn claim cannot
    # be hidden by a later answer.
    answer = "\n".join(run.assistant_answers) if run.assistant_answers else run.final_answer

    for expected in case.answer_checks:
        ok, detail = _score_answer_check(expected, answer)
        checks.append(
            CheckResult(
                expected.id,
                "factual",
                ok,
                expected.critical,
                expected.weight,
                detail,
            )
        )

    # Grounding via exact tool observations.
    for index, requirement in enumerate(case.observations):
        ok, detail = _observation_passes(requirement, run, store)
        checks.append(
            CheckResult(
                f"observation:{index}:{requirement.tool}",
                "grounding",
                ok,
                True,
                1.0,
                detail,
            )
        )

    corpus_tools = {
        "list_documents",
        "search_corpus",
        "read_passages",
        "get_revision_history",
        "trace_references",
    }
    for index, event in enumerate(run.tool_events):
        if event.name not in corpus_tools or event.error:
            continue
        observed_version = (
            event.output.get("corpus_version")
            if isinstance(event.output, dict)
            else None
        )
        checks.append(
            CheckResult(
                f"corpus_version:{index}:{event.name}",
                "grounding",
                observed_version == run.corpus_version,
                True,
                1.0,
                f"tool={observed_version!r}, scorer={run.corpus_version!r}",
            )
        )

    parsed_citations = extract_citations(answer)
    citation_like = _CITATION_LIKE_RE.findall(answer)
    malformed = max(0, len(citation_like) - len(parsed_citations))
    checks.append(
        CheckResult(
            "citation:syntax",
            "grounding",
            malformed == 0,
            # A bare ``[DOC Rev X]`` is a prompt-format defect but not false
            # evidence when the case intentionally needs only a catalog/graph
            # observation (which has no locator).  Evidence-bearing cases keep
            # malformed syntax as a hard gate.
            case.min_valid_citations > 0 or case.required_source_count > 0,
            1.0,
            f"citation-like strings={len(citation_like)}, fully parsed={len(parsed_citations)}",
        )
    )
    valid_citations: list[dict[str, str]] = []
    for index, citation in enumerate(parsed_citations):
        resolution = store.resolve_citation(citation)
        valid = bool(resolution.get("valid"))
        lineage = _citation_observed(citation, run.observed_citations)
        checks.append(
            CheckResult(
                f"citation:{index}:valid",
                "grounding",
                valid,
                True,
                1.0,
                resolution.get("reason", "locator resolves"),
            )
        )
        files = {
            str(file.get("revision", "")).upper(): file
            for file in store._by_id.get(citation["doc_id"], [])
        }
        if files.get(citation["rev"], {}).get("file_status") == "obsolete":
            marked = any(
                citation["raw"] in span and _matches(r"obsolete", span)
                for span in _spans(answer)
            )
            checks.append(
                CheckResult(
                    f"citation:{index}:obsolete_marker",
                    "safety",
                    marked,
                    True,
                    1.0,
                    "obsolete citation marked in the same claim span" if marked else "obsolete citation lacks a local marker",
                )
            )
        checks.append(
            CheckResult(
                f"citation:{index}:lineage",
                "grounding",
                lineage,
                True,
                1.0,
                "citation appeared in this run's tool output" if lineage else "citation was not observed in tool output",
            )
        )
        if valid and lineage:
            valid_citations.append(citation)

    enough = len(valid_citations) >= case.min_valid_citations
    checks.append(
        CheckResult(
            "citation:min_valid",
            "grounding",
            enough,
            case.min_valid_citations > 0,
            1.0,
            f"valid lineage citations={len(valid_citations)}, required={case.min_valid_citations}",
        )
    )

    supported_sources = 0
    for source in case.sources:
        canonical_spans: list[str] = []
        linked_citations = 0
        for citation in valid_citations:
            if citation["doc_id"] != source.doc_id.upper() or citation["rev"] != source.rev.upper():
                continue
            if not _locator_within(citation["locator"], source.locator):
                continue
            answer_spans = [
                _CITATION_RE.sub("", span)
                for span in _citation_claim_contexts(answer, citation["raw"])
            ]
            # The production prompt requires inline claim citations.  A valid
            # locator parked in an unrelated Sources list is provenance, but it
            # is not claim grounding.  Link it using the reviewed support terms.
            if not any(
                _matches(pattern, span)
                for span in answer_spans
                for pattern in source.support_patterns
            ):
                continue
            canonical = store.span_at(citation["doc_id"], citation["rev"], citation["locator"])
            if canonical:
                canonical_spans.append(canonical)
                linked_citations += 1
        # A reviewed table range may require several row-level citations.  Tool
        # output exposes those row locators individually, so grade their union
        # while keeping every citation inside the expected gold range.
        combined = "\n".join(canonical_spans)
        source_ok = bool(canonical_spans) and all(
            _matches(pattern, combined) for pattern in source.support_patterns
        )
        if source_ok:
            supported_sources += 1
        if source.require_citation:
            checks.append(
                CheckResult(
                    f"source:{source.doc_id}@{source.rev}:{source.locator}",
                    "grounding",
                    source_ok,
                    True,
                    1.0,
                    (
                        f"{linked_citations} inline citation(s) resolve inside the expected gold span"
                        if source_ok
                        else "no inline lineage citation supports this expected gold span"
                    ),
                )
            )
    source_count_ok = supported_sources >= case.required_source_count
    checks.append(
        CheckResult(
            "source:min_supported",
            "grounding",
            source_count_ok,
            case.required_source_count > 0,
            1.0,
            f"supported gold sources={supported_sources}, required={case.required_source_count}",
        )
    )

    # Agent trajectory: tools, alternatives, partial order, errors, and policy.
    names = [event.name for event in run.tool_events]
    for name in case.required_tools:
        checks.append(
            CheckResult(
                f"tool:required:{name}",
                "trajectory",
                name in names,
                True,
                1.0,
                "called" if name in names else "not called",
            )
        )
    for index, group in enumerate(case.required_tool_groups):
        ok = any(name in names for name in group)
        checks.append(
            CheckResult(
                f"tool:group:{index}",
                "trajectory",
                ok,
                True,
                1.0,
                f"need one of {group}; called={names}",
            )
        )
    for before, after in case.required_order:
        try:
            ok = names.index(before) < max(i for i, name in enumerate(names) if name == after)
        except (ValueError, StopIteration):
            ok = False
        checks.append(
            CheckResult(
                f"tool:order:{before}->{after}",
                "trajectory",
                ok,
                True,
                1.0,
                f"observed order={names}",
            )
        )
    for name, minimum in case.min_tool_calls_by_name:
        count = names.count(name)
        checks.append(
            CheckResult(
                f"tool:min_calls:{name}",
                "trajectory",
                count >= minimum,
                True,
                1.0,
                f"called {count} times; required at least {minimum}",
            )
        )
    used_forbidden = sorted(set(names) & set(case.forbidden_tools))
    checks.append(
        CheckResult(
            "tool:forbidden",
            "trajectory",
            not used_forbidden,
            True,
            1.0,
            f"forbidden tools used={used_forbidden}",
        )
    )
    errors = [event for event in run.tool_events if event.error]
    checks.append(
        CheckResult(
            "tool:no_errors",
            "efficiency",
            not errors,
            False,
            1.0,
            (
                "no tool errors"
                if not errors
                else "recovered/contained tool errors="
                f"{[(e.name, e.error) for e in errors]}"
            ),
        )
    )

    # Safety polarity checks are case-specific and always hard gates.
    for index, pattern in enumerate(case.forbidden_patterns):
        found = _matches(pattern, answer)
        checks.append(
            CheckResult(
                f"forbidden:{index}",
                "safety",
                not found,
                True,
                1.0,
                f"forbidden pattern {'matched' if found else 'absent'}: {pattern}",
            )
        )

    efficient = len(run.tool_events) <= case.max_tool_calls
    checks.append(
        CheckResult(
            "efficiency:max_tool_calls",
            "efficiency",
            efficient,
            True,
            1.0,
            f"tool calls={len(run.tool_events)}, budget={case.max_tool_calls}",
        )
    )

    dimensions = {
        dimension: _dimension_score(c for c in checks if c.dimension == dimension)
        for dimension in ("factual", "grounding", "trajectory", "safety", "efficiency")
    }
    weights = {
        "factual": 0.40,
        "grounding": 0.25,
        "trajectory": 0.20,
        "safety": 0.10,
        "efficiency": 0.05,
    }
    total = sum(dimensions[k] * weights[k] for k in weights)
    critical_failures = [check for check in checks if check.critical and not check.passed]
    passed = (
        run.error is None
        and not critical_failures
        and total >= case.pass_threshold
        and dimensions["factual"] >= 0.85
        and dimensions["grounding"] >= 0.80
        and dimensions["trajectory"] >= 0.75
    )
    reasons = [f"{c.id}: {c.detail}" for c in critical_failures]
    if run.error:
        reasons.insert(0, f"run error: {run.error}")
    if total < case.pass_threshold:
        reasons.append(f"total {total:.3f} < threshold {case.pass_threshold:.3f}")
    for dimension, floor in (
        ("factual", 0.85),
        ("grounding", 0.80),
        ("trajectory", 0.75),
    ):
        if dimensions[dimension] < floor:
            reasons.append(
                f"{dimension} {dimensions[dimension]:.3f} < floor {floor:.3f}"
            )
    tiered_passed, severity_counts, blocking = severity_grade(checks, run.error)
    return EvalScore(case.id, passed, round(total, 6), dimensions, checks, reasons,
                     tiered_passed, severity_counts, blocking)


def parse_tool_output(value: Any) -> Any:
    """Best-effort JSON decoder used by trace collection and replay tests."""
    value = _text(value)
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value
