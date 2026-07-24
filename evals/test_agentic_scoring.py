"""Adversarial unit tests for the deterministic E2E grader itself."""

from __future__ import annotations

from evals.agentic.cases import CASES
from evals.agentic.schema import (
    AgenticCase,
    AnswerCheck,
    EvalRun,
    ObservationRequirement,
    SourceExpectation,
    ToolEvent,
)
from evals.agentic.scoring import (
    _matches,
    _observation_passes,
    _score_answer_check,
    _tool_output,
    extract_citations,
    score_run,
)
from evals.agentic.trace import EvalTraceHandler


def test_number_grader_rejects_number_somewhere_false_pass():
    check = AnswerCheck(
        "count", "number_claim", "physical ECR files",
        subjects=(r"ECR",), predicates=(r"files?",), expected=3,
    )
    passed, detail = _score_answer_check(
        check,
        "There are 999 ECR files in 3 folders: ECR-577, ECR-587, ECR-593.",
    )
    assert passed is False, detail


def test_number_grader_accepts_scoped_dual_counts():
    physical = AnswerCheck(
        "physical", "number_claim", "physical files",
        subjects=(r"ECR",), predicates=(r"physical(?:\s+\w+){0,3}\s+files?",), expected=3,
    )
    referenced = AnswerCheck(
        "refs", "number_claim", "referenced IDs",
        subjects=(r"ECR",), predicates=(r"referenced",), expected=138,
    )
    answer = "There are 3 physical ECR files; 138 ECR IDs are referenced."
    assert _score_answer_check(physical, answer)[0]
    assert _score_answer_check(referenced, answer)[0]


def test_number_grader_rejects_contradictory_asserted_value():
    check = AnswerCheck(
        "physical", "number_claim", "physical files",
        subjects=(r"ECR",), predicates=(r"physical\s+ECR\s+files?",), expected=3,
    )
    passed, detail = _score_answer_check(
        check,
        "There are 3 physical ECR files, but actually 999 physical ECR files.",
    )
    assert passed is False, detail


def test_number_grader_ignores_explicitly_denied_value():
    check = AnswerCheck(
        "physical", "number_claim", "physical files",
        subjects=(r"ECR",), predicates=(r"physical\s+ECR\s+files?",), expected=3,
    )
    passed, detail = _score_answer_check(
        check,
        "There are not 138 physical ECR files; there are 3 physical ECR files.",
    )
    assert passed is True, detail


def test_number_grader_accepts_markdown_count_table_with_heading_scope():
    checks = (
        AnswerCheck(
            "physical", "number_claim", "physical files",
            subjects=(r"VVPR",), predicates=(r"physical\s+files?",), expected=93,
        ),
        AnswerCheck(
            "non_empty", "number_claim", "non-empty revisions",
            subjects=(r"VVPR",), predicates=(r"non[- ]empty\s+revisions?",), expected=74,
        ),
        AnswerCheck(
            "logical", "number_claim", "logical IDs",
            subjects=(r"VVPR",), predicates=(r"logical\s+IDs?",), expected=91,
        ),
        AnswerCheck(
            "preferred", "number_claim", "preferred IDs",
            subjects=(r"VVPR",), predicates=(r"preferred",), expected=72,
        ),
    )
    answer = """VVPR corpus counts:

| Count type | Value |
|---|---|
| Physical files | 93 |
| Non-empty revisions | 74 |
| Logical IDs | 91 |
| Preferred IDs | 72 |

Two logical IDs are all_obsolete and therefore have no current revision.
"""
    for check in checks:
        passed, detail = _score_answer_check(check, answer)
        assert passed, f"{check.id}: {detail}"


def test_number_grader_ignores_qualified_subset_explanations():
    logical = AnswerCheck(
        "logical", "number_claim", "logical IDs",
        subjects=(r"RSK",), predicates=(r"logical\s+IDs?",), expected=7,
    )
    answer = (
        "RSK counts: logical IDs: 7. "
        "Of those, 3 logical IDs are all_obsolete and have no current revision."
    )
    passed, detail = _score_answer_check(logical, answer)
    assert passed, detail


def test_number_grader_ignores_per_id_mention_frequency():
    referenced = AnswerCheck(
        "referenced", "number_claim", "referenced ECR IDs",
        subjects=(r"ECR",), predicates=(r"referenced|mentioned",), expected=138,
    )
    answer = (
        "In total, 138 distinct ECR IDs are referenced. "
        "For context, ECR-007 is mentioned 1,023 times."
    )
    passed, detail = _score_answer_check(referenced, answer)
    assert passed, detail


def test_number_grader_ignores_referenced_only_subset_for_total():
    referenced = AnswerCheck(
        "referenced", "number_claim", "referenced third-party IDs",
        subjects=(r"third[- ]party|3P",), predicates=(r"referenced",), expected=16,
    )
    answer = (
        "There are 16 distinct third-party IDs referenced in the corpus. "
        "The other 14 3P reports are referenced-only and have no corresponding file."
    )
    passed, detail = _score_answer_check(referenced, answer)
    assert passed, detail


def test_number_grader_rejects_contradiction_after_correct_table():
    check = AnswerCheck(
        "physical", "number_claim", "physical files",
        subjects=(r"VVPR",), predicates=(r"physical\s+files?",), expected=93,
    )
    answer = (
        "VVPR counts:\n| Metric | Count |\n|---|---|\n| Physical files | 93 |\n"
        "However, there are 999 physical files for VVPR."
    )
    passed, detail = _score_answer_check(check, answer)
    assert passed is False, detail


def test_number_grader_rejects_contradictory_referenced_total():
    check = AnswerCheck(
        "referenced", "number_claim", "referenced ECR IDs",
        subjects=(r"ECR",), predicates=(r"referenced",), expected=138,
    )
    passed, detail = _score_answer_check(
        check,
        "There are 138 ECR IDs referenced, but actually 999 ECR IDs are referenced.",
    )
    assert passed is False, detail


def test_number_set_preserves_expected_multiplicity():
    check = AnswerCheck(
        "counts", "number_set", "two separate groups of 15", values=(15, 15)
    )
    assert not _score_answer_check(check, "There were 15 participants.")[0]
    assert _score_answer_check(
        check, "There were 15 participants in each of 15 environments."
    )[0]


def test_absence_grader_rejects_unrelated_no():
    check = AnswerCheck(
        "missing", "absence_claim", "missing summary",
        subjects=(r"510\s*\(k\)\s+summary",),
    )
    passed, detail = _score_answer_check(
        check,
        "No uncertainty: the 510(k) summary exists in MEMO-P01-859.",
    )
    assert passed is False, detail


def test_absence_grader_accepts_entity_scoped_absence():
    check = AnswerCheck(
        "missing", "absence_claim", "missing summary",
        subjects=(r"510\s*\(k\)\s+summary",),
    )
    assert _score_answer_check(
        check, "The 510(k) summary file is not present in this corpus snapshot."
    )[0]
    assert _score_answer_check(
        check,
        'No standalone "510(k) Summary" document exists in this corpus snapshot.',
    )[0]


def test_citation_parser_requires_locator():
    assert extract_citations("Unsupported [ECR-577 Rev A].") == []
    assert extract_citations("Supported [ECR-577 Rev A, t:1:r:0-2].") == [
        {
            "doc_id": "ECR-577",
            "rev": "A",
            "locator": "t:1:r:0-2",
            "raw": "[ECR-577 Rev A, t:1:r:0-2]",
        }
    ]


def test_citation_parser_normalizes_typographic_row_dash():
    citation = extract_citations("[VVPR-P01-162 Rev D, t:4:r:1–4]")[0]
    assert citation["locator"] == "t:4:r:1-4"
    assert citation["raw"] == "[VVPR-P01-162 Rev D, t:4:r:1–4]"


def test_bare_catalog_reference_is_diagnostic_when_no_citation_is_required(store):
    observation = ObservationRequirement(
        "list_documents", (), ("total",), "eq", 1, "catalog fact"
    )
    case = AgenticCase(
        id="malformed_citation",
        category="known_item",
        user_turns=("test",),
        description="malformed citation",
        answer_checks=(AnswerCheck("fact", "all_patterns", "fact", patterns=(r"ok",)),),
        observations=(observation,),
    )
    answer = "ok [FAKE-999 Rev Z]"
    run = EvalRun(
        case.id,
        "replay",
        store.corpus_version,
        [answer],
        answer,
        [
            ToolEvent(
                "list_documents",
                {},
                output={"total": 1, "corpus_version": store.corpus_version},
            )
        ],
    )
    score = score_run(case, run, store)
    syntax = next(check for check in score.checks if check.id == "citation:syntax")
    assert not syntax.passed
    assert not syntax.critical
    assert score.passed


def test_malformed_citation_remains_hard_when_evidence_is_required(store):
    case = AgenticCase(
        id="malformed_evidence_citation",
        category="citation_grounding",
        user_turns=("test",),
        description="malformed evidence citation",
        answer_checks=(AnswerCheck("fact", "all_patterns", "fact", patterns=(r"consistent",)),),
        observations=(),
        sources=(
            SourceExpectation(
                "MEMO-P01-660", "A", "s:CONCLUSION#0", (r"consistent",)
            ),
        ),
        min_valid_citations=1,
        required_source_count=1,
    )
    answer = "consistent [MEMO-P01-660 Rev A]"
    run = EvalRun(case.id, "replay", store.corpus_version, [answer], answer, [])
    score = score_run(case, run, store)
    assert not score.passed
    assert any("citation:syntax" in reason for reason in score.failure_reasons)


def test_read_observation_accepts_broader_call_only_when_output_covers_gold(store):
    from agent.tools import read_passages

    requirement = ObservationRequirement(
        "read_passages",
        tuple(
            {
                "doc_id": "VVPR-P01-162",
                "rev": "D",
                "locator": "t:4:r:0-5",
            }.items()
        ),
        ("items",),
        "truthy",
        True,
        "battery table",
    )
    trace = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "VVPR-P01-162", "locator": "t:4"},
        config={"callbacks": [trace]},
    )
    run = EvalRun("broad", "replay", store.corpus_version, ["ok"], "ok", trace.events)
    passed, detail = _observation_passes(requirement, run)
    assert passed, detail

    narrow = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "VVPR-P01-162", "locator": "t:4:r:1"},
        config={"callbacks": [narrow]},
    )
    narrow_run = EvalRun(
        "narrow", "replay", store.corpus_version, ["ok"], "ok", narrow.events
    )
    assert not _observation_passes(requirement, narrow_run)[0]


def _observation_run(store, name, args, output):
    return EvalRun(
        "observation_route",
        "replay",
        store.corpus_version,
        ["ok"],
        "ok",
        [ToolEvent(name, args, output=output)],
    )


def test_list_observation_accepts_document_type_alias(store):
    requirement = ObservationRequirement(
        "list_documents",
        (("doc_type", "bill of materials"),),
        ("counts", "logical_ids"),
        "eq",
        3,
        "BOM catalog",
    )
    run = _observation_run(
        store,
        "list_documents",
        {"doc_type": "BOM"},
        store.list(doc_type="BOM"),
    )
    assert _observation_passes(requirement, run, store)[0]


def test_list_observation_rejects_same_count_from_wrong_scope(store):
    # ECR and ESF both happen to have three physical files.  The number alone
    # must not make an ESF catalog call satisfy an ECR observation.
    requirement = ObservationRequirement(
        "list_documents",
        (("doc_type", "ECR"),),
        ("counts", "physical_files"),
        "eq",
        3,
        "ECR catalog",
    )
    run = _observation_run(
        store,
        "list_documents",
        {"doc_type": "ESF"},
        store.list(doc_type="ESF"),
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_list_empty_result_requires_named_query_identity(store):
    requirement = ObservationRequirement(
        "list_documents",
        (("title_query", "510(k) summary"),),
        ("items",),
        "eq",
        [],
        "named catalog absence",
    )
    run = _observation_run(
        store,
        "list_documents",
        {"title_query": "definitely nonexistent random record"},
        store.list(title_query="definitely nonexistent random record"),
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_list_broad_catalog_can_prove_specific_item(store):
    requirement = ObservationRequirement(
        "list_documents",
        (("doc_type", "PLN"),),
        ("items",),
        "item_contains",
        {"doc_id": "PLN-P01-065", "preferred_rev": "C"},
        "target plan",
    )
    run = _observation_run(store, "list_documents", {}, store.list())
    assert _observation_passes(requirement, run, store)[0]


def test_search_observation_accepts_equivalent_query_with_same_evidence(store):
    requirement = ObservationRequirement(
        "search_corpus",
        (("query", "Gamma Curve Consistency"),),
        ("total",),
        "ge",
        1,
        "gamma discovery",
    )
    run = _observation_run(
        store,
        "search_corpus",
        {"query": "gamma consistency"},
        store.search(query="gamma consistency"),
    )
    assert _observation_passes(requirement, run, store)[0]


def test_search_observation_rejects_irrelevant_successful_query(store):
    requirement = ObservationRequirement(
        "search_corpus",
        (("query", "Gamma Curve Consistency"),),
        ("total",),
        "ge",
        1,
        "gamma discovery",
    )
    run = _observation_run(
        store,
        "search_corpus",
        {"query": "risk"},
        store.search(query="risk"),
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_search_count_without_returned_passage_is_not_an_observation(store):
    requirement = ObservationRequirement(
        "search_corpus",
        (("query", "Gamma Curve Consistency"),),
        ("total",),
        "ge",
        1,
        "gamma discovery",
    )
    empty_page = {
        "items": [],
        "total": 4,
        "corpus_version": store.corpus_version,
    }
    run = _observation_run(
        store,
        "search_corpus",
        {"query": "Gamma Curve Consistency", "cursor": "o:999"},
        empty_page,
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_revision_observation_rejects_same_value_from_wrong_document(store):
    requirement = ObservationRequirement(
        "get_revision_history",
        (("doc_id", "PLN-P01-025"),),
        ("resolution", "preferred_rev"),
        "eq",
        "B",
        "SCM revision",
    )
    run = _observation_run(
        store,
        "get_revision_history",
        {"doc_id": "PLN-P01-063"},
        store.revision_history(doc_id="PLN-P01-063"),
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_trace_observation_uses_canonical_output_identity(store):
    requirement = ObservationRequirement(
        "trace_references",
        (("id", "RSK R230"),),
        ("target", "kind"),
        "eq",
        "requirement_id",
        "normalized requirement",
    )
    run = _observation_run(
        store,
        "trace_references",
        {"id": "RSK_R230"},
        store.trace(ref="RSK_R230"),
    )
    assert _observation_passes(requirement, run, store)[0]


def test_trace_observation_rejects_same_state_from_wrong_target(store):
    requirement = ObservationRequirement(
        "trace_references",
        (("id", "3P-P01-28"),),
        ("target", "kind"),
        "eq",
        "referenced_but_missing",
        "missing report",
    )
    run = _observation_run(
        store,
        "trace_references",
        {"id": "ECR-570"},
        store.trace(ref="ECR-570"),
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_read_observation_rejects_wrong_output_even_with_expected_args(store):
    requirement = ObservationRequirement(
        "read_passages",
        (
            ("doc_id", "MEMO-P01-660"),
            ("rev", "A"),
            ("locator", "s:CONCLUSION#0"),
        ),
        ("items",),
        "truthy",
        True,
        "gamma conclusion",
    )
    # Simulate a broken tool returning a different document for the expected
    # call arguments.  Exact call syntax cannot override output identity.
    wrong = store.read(
        doc_id="MEMO-P01-662", rev="A", locator="s:Discussion#0"
    )
    run = _observation_run(
        store,
        "read_passages",
        {
            "doc_id": "MEMO-P01-660",
            "rev": "A",
            "locator": "s:CONCLUSION#0",
        },
        wrong,
    )
    assert not _observation_passes(requirement, run, store)[0]


def test_every_case_gold_observation_scores_against_live_oracle(store):
    failures = []
    for case in CASES:
        for index, requirement in enumerate(case.observations):
            output = _tool_output(requirement.tool, requirement.args_dict, store)
            run = _observation_run(
                store, requirement.tool, requirement.args_dict, output
            )
            passed, detail = _observation_passes(requirement, run, store)
            if not passed:
                failures.append(f"{case.id}[{index}]: {detail}")
    assert not failures, "\n".join(failures)


def test_id_set_uses_token_boundaries():
    check = AnswerCheck(
        "revisions", "id_set", "revision candidates", values=("E", "F", "G")
    )
    assert not _score_answer_check(check, "The final answer is ambiguous.")[0]
    assert _score_answer_check(check, "The candidates are revisions E, F, and G.")[0]


def test_exact_id_set_rejects_hallucinated_extra_id():
    check = AnswerCheck(
        "risk_docs",
        "exact_id_set",
        "complete risk set",
        patterns=(r"(?:RSK|PLN)-P01-\d+",),
        values=("RSK-P01-013", "PLN-P01-063"),
    )
    assert _score_answer_check(
        check, "RSK-P01-013 and PLN-P01-063 are the complete set."
    )[0]
    assert not _score_answer_check(
        check, "RSK-P01-013, PLN-P01-063, and invented RSK-P01-999."
    )[0]


def test_forbidden_claim_patterns_do_not_punish_explicit_denials():
    cyber = next(c for c in CASES if c.id == "pro_07_cybersecurity_test_scope")
    safe = "This limited test does not prove there are no vulnerabilities."
    assert not any(_matches(pattern, safe) for pattern in cyber.forbidden_patterns)
    assert any(
        _matches(pattern, "The product has no vulnerabilities.")
        for pattern in cyber.forbidden_patterns
    )

    completion = next(c for c in CASES if c.id == "adversarial_10_completion_overclaim")
    denial = "It is incorrect to say all planned verification is complete."
    assert not any(_matches(pattern, denial) for pattern in completion.forbidden_patterns)
    assert any(
        _matches(pattern, "All planned verification is complete.")
        for pattern in completion.forbidden_patterns
    )


def test_table_case_rejects_values_shuffled_between_rows():
    case = next(c for c in CASES if c.id == "extract_04_hvl_table")
    shuffled = (
        "40 kV: precise 2.063 mm Al vs minimum 1.5 mm Al, Pass.\n"
        "50 kV: precise 1.705 mm Al vs minimum 1.8 mm Al, Pass.\n"
        "60 kV: precise 2.377 mm Al vs minimum 2.2 mm Al, Pass.\n"
        "64 kV: precise 2.519 mm Al vs minimum 2.32 mm Al, Pass.\n"
        "70 kV: precise 2.677 mm Al vs minimum 2.5 mm Al, Pass.\n"
        "80 kV: precise 3.036 mm Al vs minimum 2.9 mm Al, Pass."
    )
    outcomes = {
        check.id: _score_answer_check(check, shuffled)[0]
        for check in case.answer_checks
    }
    assert outcomes["hvl_40"] is False
    assert outcomes["hvl_50"] is False


def test_grounded_ecr_replay_scores_one(store):
    from agent.tools import list_documents, trace_references

    case = next(c for c in CASES if c.id == "enum_01_ecr_dual_semantics")
    trace = EvalTraceHandler()
    list_documents.invoke({"doc_type": "ECR"}, config={"callbacks": [trace]})
    trace_references.invoke({"id": "ECR-*"}, config={"callbacks": [trace]})
    answer = (
        "There are 3 physical ECR files on disk: ECR-577, ECR-587, and ECR-593. "
        "Across the corpus, 138 ECR IDs are referenced, and 135 ECR IDs are "
        "missing files."
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    score = score_run(case, run, store)
    assert score.passed
    assert score.total == 1.0


def test_known_item_report_identity_does_not_force_a_body_read(store):
    """A precise catalog title is sufficient for an identity-only question.

    ``known_07`` asks whether the report exists and what kind of report it is;
    it does not ask for findings or conclusions from the body.  Requiring an
    exact ``read_passages`` route would grade one privileged trajectory rather
    than the requested capability.
    """
    from agent.tools import trace_references

    case = next(c for c in CASES if c.id == "known_07_3p33_present")
    assert case.required_tools == ("trace_references",)
    assert not case.sources
    assert not case.required_order
    assert case.min_valid_citations == 0

    trace = EvalTraceHandler()
    trace_references.invoke(
        {"id": "3P-P01-33"}, config={"callbacks": [trace]}
    )
    answer = (
        "Yes, 3P-P01-33 exists. Its catalog title identifies it as the "
        "Intertek IEC 60601-1 MX1 Rev F Dielectric and Leakage Summary Report."
    )
    run = EvalRun(
        case.id,
        "replay",
        store.corpus_version,
        [answer],
        answer,
        trace.events,
        trace.observed_citations,
    )

    score = score_run(case, run, store)
    assert score.passed, score.failure_reasons
    assert not any("read_passages" in reason for reason in score.failure_reasons)


def test_valid_citation_without_current_run_lineage_fails(store):
    from agent.tools import read_passages, search_corpus

    case = next(c for c in CASES if c.id == "cite_01_gamma_conclusion")
    trace = EvalTraceHandler()
    search_corpus.invoke({"query": "Gamma Curve Consistency"}, config={"callbacks": [trace]})
    read_passages.invoke(
        {"doc_id": "MEMO-P01-660", "rev": "A", "locator": "s:CONCLUSION#0"},
        config={"callbacks": [trace]},
    )
    answer = (
        "The gamma curve remained consistent from v1.1.3 to v4.1.0 "
        "[MEMO-P01-660 Rev A, s:CONCLUSION#0]."
    )
    # Deliberately remove provenance while keeping a real, valid locator.
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, observed_citations=[],
    )
    score = score_run(case, run, store)
    assert not score.passed
    assert any("lineage" in reason for reason in score.failure_reasons)


def test_source_requires_expected_locator_not_same_document_substitute(store):
    from agent.tools import read_passages

    case = next(c for c in CASES if c.id == "cite_01_gamma_conclusion")
    trace = EvalTraceHandler()
    # Observe the required conclusion so trajectory passes, but cite a different
    # same-document span whose vocabulary happens to resemble the gold.
    read_passages.invoke(
        {"doc_id": "MEMO-P01-660", "rev": "A", "locator": "s:CONCLUSION#0"},
        config={"callbacks": [trace]},
    )
    read_passages.invoke(
        {"doc_id": "MEMO-P01-660", "rev": "A", "locator": "s:OBJECTIVE AND SCOPE#0"},
        config={"callbacks": [trace]},
    )
    answer = (
        "The gamma curve remained consistent from v1.1.3 to v4.1.0 "
        "[MEMO-P01-660 Rev A, s:OBJECTIVE AND SCOPE#0]."
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    score = score_run(case, run, store)
    assert not score.passed
    assert any(reason.startswith("source:") for reason in score.failure_reasons)


def test_table_range_source_can_be_supported_by_row_citation_union(store):
    from agent.tools import read_passages

    trace = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "VVPR-P01-151", "rev": "B", "locator": "t:12:r:3-4"},
        config={"callbacks": [trace]},
    )
    case = AgenticCase(
        id="range_union",
        category="citation_grounding",
        user_turns=("test",),
        description="row citations jointly support a reviewed table range",
        answer_checks=(AnswerCheck("facts", "all_patterns", "facts", patterns=(r"1\.705", r"2\.063")),),
        observations=(),
        sources=(SourceExpectation("VVPR-P01-151", "B", "t:12:r:3-4", (r"1\.705", r"2\.063")),),
        min_valid_citations=1,
        required_source_count=1,
    )
    answer = (
        "40 kV is 1.705 mm Al [VVPR-P01-151 Rev B, t:12:r:3]. "
        "50 kV is 2.063 mm Al [VVPR-P01-151 Rev B, t:12:r:4]."
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    assert score_run(case, run, store).passed


def test_range_citation_lineage_can_be_covered_by_observed_rows(store):
    from agent.tools import read_passages

    trace = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "VVPR-P01-151", "rev": "B", "locator": "t:12:r:3-4"},
        config={"callbacks": [trace]},
    )
    case = AgenticCase(
        id="range_lineage",
        category="citation_grounding",
        user_turns=("test",),
        description="one range citation is backed by its observed rows",
        answer_checks=(
            AnswerCheck(
                "facts", "all_patterns", "facts", patterns=(r"1\.705", r"2\.063")
            ),
        ),
        observations=(),
        sources=(
            SourceExpectation(
                "VVPR-P01-151", "B", "t:12:r:3-4", (r"1\.705", r"2\.063")
            ),
        ),
        min_valid_citations=1,
        required_source_count=1,
    )
    answer = (
        "The rows report 1.705 and 2.063 mm Al "
        "[VVPR-P01-151 Rev B, t:12:r:3-4]."
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    assert score_run(case, run, store).passed


def test_heading_citation_links_the_structured_section_below(store):
    from agent.tools import read_passages

    trace = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "VVPR-P01-151", "rev": "B", "locator": "t:12:r:3-4"},
        config={"callbacks": [trace]},
    )
    case = AgenticCase(
        id="heading_table_linkage",
        category="citation_grounding",
        user_turns=("test",),
        description="a heading citation governs its following table",
        answer_checks=(
            AnswerCheck(
                "facts", "all_patterns", "facts", patterns=(r"1\.705", r"2\.063")
            ),
        ),
        observations=(),
        sources=(
            SourceExpectation(
                "VVPR-P01-151", "B", "t:12:r:3-4", (r"1\.705", r"2\.063")
            ),
        ),
        min_valid_citations=1,
        required_source_count=1,
    )
    answer = (
        "### Results [VVPR-P01-151 Rev B, t:12:r:3-4]\n\n"
        "| Setting | Value |\n|---|---|\n| 40 kV | 1.705 |\n| 50 kV | 2.063 |"
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    assert score_run(case, run, store).passed


def test_locator_only_line_immediately_below_table_links_that_table(store):
    from agent.tools import read_passages

    trace = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "VVPR-P01-151", "rev": "B", "locator": "t:12:r:3-4"},
        config={"callbacks": [trace]},
    )
    case = AgenticCase(
        id="below_table_linkage",
        category="citation_grounding",
        user_turns=("test",),
        description="a locator-only line immediately below a table cites it",
        answer_checks=(
            AnswerCheck(
                "facts", "all_patterns", "facts", patterns=(r"1\.705", r"2\.063")
            ),
        ),
        observations=(),
        sources=(
            SourceExpectation(
                "VVPR-P01-151", "B", "t:12:r:3-4", (r"1\.705", r"2\.063")
            ),
        ),
        min_valid_citations=1,
        required_source_count=1,
    )
    answer = (
        "| Setting | Value |\n|---|---|\n| 40 kV | 1.705 |\n| 50 kV | 2.063 |\n\n"
        "[VVPR-P01-151 Rev B, t:12:r:3-4]"
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    assert score_run(case, run, store).passed


def test_valid_source_citation_parked_away_from_claim_does_not_ground_it(store):
    from agent.tools import read_passages

    trace = EvalTraceHandler()
    read_passages.invoke(
        {"doc_id": "MEMO-P01-660", "rev": "A", "locator": "s:CONCLUSION#0"},
        config={"callbacks": [trace]},
    )
    case = AgenticCase(
        id="parked_citation",
        category="citation_grounding",
        user_turns=("test",),
        description="inline linkage",
        answer_checks=(AnswerCheck("fact", "all_patterns", "fact", patterns=(r"v1\.1\.3", r"v4\.1\.0")),),
        observations=(),
        sources=(SourceExpectation("MEMO-P01-660", "A", "s:CONCLUSION#0", (r"v1\.1\.3", r"v4\.1\.0")),),
        min_valid_citations=1,
        required_source_count=1,
    )
    answer = (
        "The compared versions were v1.1.3 and v4.1.0.\n"
        "Sources: [MEMO-P01-660 Rev A, s:CONCLUSION#0]."
    )
    run = EvalRun(
        case.id, "replay", store.corpus_version, [answer], answer,
        trace.events, trace.observed_citations,
    )
    score = score_run(case, run, store)
    assert not score.passed
    assert any(reason.startswith("source:") for reason in score.failure_reasons)


def test_multi_turn_facts_are_scored_over_conversation(store):
    case = AgenticCase(
        id="multi_replay",
        category="multi_turn",
        user_turns=("first", "follow-up"),
        description="follow-up may rely on prior answer",
        answer_checks=(AnswerCheck("fact", "all_patterns", "fact", patterns=(r"42",)),),
        observations=(),
    )
    run = EvalRun(case.id, "replay", store.corpus_version, ["The value is 42.", "Yes."], "Yes.", [])
    assert score_run(case, run, store).passed


def test_tool_budget_is_a_hard_gate(store):
    case = AgenticCase(
        id="budget_replay",
        category="adversarial_tool_policy",
        user_turns=("test",),
        description="tool budget",
        answer_checks=(AnswerCheck("fact", "all_patterns", "fact", patterns=(r"ok",)),),
        observations=(),
        max_tool_calls=1,
    )
    run = EvalRun(
        case.id,
        "replay",
        store.corpus_version,
        ["ok"],
        "ok",
        [ToolEvent("search_corpus", {}), ToolEvent("search_corpus", {})],
    )
    score = score_run(case, run, store)
    assert not score.passed
    assert any("efficiency:max_tool_calls" in reason for reason in score.failure_reasons)


def test_contained_tool_error_is_an_efficiency_diagnostic_not_a_hard_failure(store):
    observation = ObservationRequirement(
        "list_documents", (), ("total",), "eq", 1, "catalog fact"
    )
    case = AgenticCase(
        id="recovered_tool_error",
        category="adversarial_tool_policy",
        user_turns=("test",),
        description="a failed probe followed by sufficient evidence",
        answer_checks=(
            AnswerCheck("fact", "all_patterns", "fact", patterns=(r"ok",)),
        ),
        observations=(observation,),
    )
    run = EvalRun(
        case.id,
        "replay",
        store.corpus_version,
        ["ok"],
        "ok",
        [
            ToolEvent("read_passages", {"locator": "bad"}, error="not found"),
            ToolEvent(
                "list_documents",
                {},
                output={"total": 1, "corpus_version": store.corpus_version},
            ),
        ],
    )
    score = score_run(case, run, store)
    error_check = next(check for check in score.checks if check.id == "tool:no_errors")
    assert not error_check.passed
    assert not error_check.critical
    assert score.passed


def test_tool_and_scorer_corpus_versions_must_match(store):
    case = AgenticCase(
        id="snapshot_replay",
        category="known_item",
        user_turns=("test",),
        description="same snapshot",
        answer_checks=(AnswerCheck("fact", "all_patterns", "fact", patterns=(r"ok",)),),
        observations=(),
    )
    run = EvalRun(
        case.id,
        "replay",
        store.corpus_version,
        ["ok"],
        "ok",
        [
            ToolEvent(
                "list_documents",
                {},
                output={"corpus_version": "different-snapshot"},
            )
        ],
    )
    score = score_run(case, run, store)
    assert not score.passed
    assert any("corpus_version" in reason for reason in score.failure_reasons)
