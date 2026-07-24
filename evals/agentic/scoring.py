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

from evals.agentic.schema import (
    AgenticCase,
    AnswerCheck,
    CheckResult,
    EvalRun,
    EvalScore,
    ObservationRequirement,
)


_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.-])-?\d+(?:\.\d+)?(?![A-Za-z0-9_.-])")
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
    return float(raw)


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
    out: list[float] = []
    for span in _spans(answer):
        if subjects and not any(_matches(p, span) for p in subjects):
            continue
        pred_matches = [
            m
            for pattern in (predicates or (r".",))
            for m in re.finditer(pattern, span, re.I)
        ]
        nums = [(m, _as_number(m.group(0))) for m in _NUMBER_RE.finditer(span)]
        subject_matches = [
            m for pattern in subjects for m in re.finditer(pattern, span, re.I)
        ]
        for pred in pred_matches:
            if not nums:
                continue
            pred_center = (pred.start() + pred.end()) / 2
            if subject_matches:
                subject = min(
                    subject_matches,
                    key=lambda match: abs(
                        ((match.start() + match.end()) / 2) - pred_center
                    ),
                )
                subject_center = (subject.start() + subject.end()) / 2
                center = (pred_center + subject_center) / 2
            else:
                center = pred_center
            nearest = min(
                nums,
                key=lambda item: abs(((item[0].start() + item[0].end()) / 2) - center),
            )
            claim_start = min(pred.start(), nearest[0].start())
            if not _is_denied_at(span, claim_start):
                out.append(nearest[1])
    return out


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


def _read_output_matches(
    event_output: Any, actual_args: dict[str, Any], expected_args: dict[str, Any]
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
    return _locators_cover(
        wanted_locator, (str(citation.get("locator", "")) for citation in citations)
    )


def _observation_passes(req: ObservationRequirement, run: EvalRun) -> tuple[bool, str]:
    matching = [
        event
        for event in run.tool_events
        if event.name == req.tool
        and (
            _args_contain(event.args, req.args_dict)
            or (
                req.tool == "read_passages"
                and _read_output_matches(event.output, event.args, req.args_dict)
            )
        )
    ]
    if not matching:
        return False, f"no {req.tool} call with args subset {req.args_dict}"
    for event in matching:
        if event.error:
            continue
        try:
            actual = _path_get(event.output, req.path) if req.path else event.output
            if _compare(actual, req.op, req.expected):
                return True, f"observed {req.tool}{req.args_dict} -> {actual!r}"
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
        ok, detail = _observation_passes(requirement, run)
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
    return EvalScore(case.id, passed, round(total, 6), dimensions, checks, reasons)


def parse_tool_output(value: Any) -> Any:
    """Best-effort JSON decoder used by trace collection and replay tests."""
    value = _text(value)
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value
