"""Typed contracts shared by the case set, runner, and deterministic grader."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class AnswerCheck:
    """One atomic claim expected in the final answer.

    Kinds are deliberately whitelisted by ``scoring.py``.  Case data never
    contains executable code or an arbitrary expression.
    """

    id: str
    kind: str
    description: str
    patterns: tuple[str, ...] = ()
    subjects: tuple[str, ...] = ()
    predicates: tuple[str, ...] = ()
    expected: str | int | float | None = None
    values: tuple[str | int | float, ...] = ()
    critical: bool = True
    weight: float = 1.0


@dataclass(frozen=True)
class ObservationRequirement:
    """A required tool observation and an independently executable gold oracle."""

    tool: str
    args: tuple[tuple[str, Any], ...] = ()
    path: tuple[str | int, ...] = ()
    op: str = "exists"
    expected: Any = None
    description: str = ""

    @property
    def args_dict(self) -> dict[str, Any]:
        return dict(self.args)


@dataclass(frozen=True)
class SourceExpectation:
    """A human-reviewed source that should ground an answer claim."""

    doc_id: str
    rev: str
    locator: str
    support_patterns: tuple[str, ...] = ()
    require_citation: bool = True
    obsolete: bool = False


@dataclass(frozen=True)
class AgenticCase:
    id: str
    category: str
    user_turns: tuple[str, ...]
    description: str
    answer_checks: tuple[AnswerCheck, ...]
    observations: tuple[ObservationRequirement, ...]
    # Business-knowledge axis, orthogonal to the search-operation category.
    # None means domain-neutral rather than "unknown".
    domain: str | None = None
    sources: tuple[SourceExpectation, ...] = ()
    forbidden_patterns: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    required_tool_groups: tuple[tuple[str, ...], ...] = ()
    required_order: tuple[tuple[str, str], ...] = ()
    min_tool_calls_by_name: tuple[tuple[str, int], ...] = ()
    forbidden_tools: tuple[str, ...] = (
        "write_file",
        "edit_file",
        "execute",
        "ls",
        "read_file",
        "glob",
        "grep",
    )
    min_valid_citations: int = 0
    required_source_count: int = 0
    max_tool_calls: int = 12
    pass_threshold: float = 0.85
    tags: tuple[str, ...] = ()


@dataclass
class ToolEvent:
    name: str
    args: dict[str, Any]
    output: Any = None
    error: str | None = None
    latency_ms: float | None = None
    run_id: str | None = None
    parent_run_id: str | None = None
    output_hash: str | None = None
    output_preview: str = ""
    turn_index: int | None = None


@dataclass
class EvalAttempt:
    """One billable execution attempt for a case.

    Attempts are kept separately from the final ``EvalRun`` so an operational
    retry cannot erase its latency, provider usage, error, or tool trajectory.
    """

    attempt: int
    assistant_answers: list[str]
    final_answer: str
    tool_events: list[ToolEvent]
    observed_citations: list[dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0
    usage_by_model: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    error_type: str | None = None
    error_status_code: int | None = None
    retryable_error: bool = False
    fatal_error: bool = False


@dataclass
class EvalRun:
    case_id: str
    model: str
    corpus_version: str
    assistant_answers: list[str]
    final_answer: str
    tool_events: list[ToolEvent]
    observed_citations: list[dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0
    usage_by_model: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    attempt: int = 1
    attempt_history: list[EvalAttempt] = field(default_factory=list)
    error_type: str | None = None
    error_status_code: int | None = None
    retryable_error: bool = False
    fatal_error: bool = False


@dataclass(frozen=True)
class CheckResult:
    id: str
    dimension: str
    passed: bool
    critical: bool
    weight: float
    detail: str


@dataclass
class EvalScore:
    case_id: str
    passed: bool
    total: float
    dimensions: dict[str, float]
    checks: list[CheckResult]
    failure_reasons: list[str]
    # Consequence-weighted verdict, reported ALONGSIDE `passed` and never
    # instead of it. See evals/agentic/severity.py and docs/design/eval.md
    # §9.5 for the tier definitions and why an unweighted AND over ~30
    # heterogeneous checks cannot report improvement.
    tiered_passed: bool = False
    severity_counts: dict[str, list[int]] | None = None
    blocking_failures: list[str] | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
