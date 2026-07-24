"""CLI for the 120-case production-agent E2E suite.

Example:
    RUN_AGENTIC_EVALS=1 uv run python -m evals.run_agentic_evals \
      --model anthropic:claude-sonnet-5 --category enumeration
"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv

from evals.agentic.cases import CASES, CATEGORIES
from evals.agentic.runner import run_suite, write_report


ROOT = Path(__file__).resolve().parent.parent


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _nonnegative_float(value: str) -> float:
    parsed = float(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def _optional_env_float(name: str) -> float | None:
    value = os.environ.get(name)
    return _nonnegative_float(value) if value is not None else None


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model",
        default=os.environ.get("EVAL_MODEL", "anthropic:claude-sonnet-5"),
    )
    parser.add_argument("--category", action="append", choices=CATEGORIES)
    parser.add_argument("--case", action="append", dest="case_ids")
    parser.add_argument("--concurrency", type=_positive_int, default=2)
    parser.add_argument("--timeout", type=_positive_float, default=90)
    parser.add_argument("--operational-attempts", type=_positive_int, default=2)
    parser.add_argument("--limit", type=_positive_int)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--input-cost-per-million",
        type=_nonnegative_float,
        default=_optional_env_float("EVAL_INPUT_COST_PER_MILLION"),
        help="Optional versioned input-token price used for estimated total USD cost.",
    )
    parser.add_argument(
        "--output-cost-per-million",
        type=_nonnegative_float,
        default=_optional_env_float("EVAL_OUTPUT_COST_PER_MILLION"),
        help="Optional versioned output-token price used for estimated total USD cost.",
    )
    args = parser.parse_args()
    if (args.input_cost_per_million is None) != (
        args.output_cost_per_million is None
    ):
        parser.error(
            "--input-cost-per-million and --output-cost-per-million must be set together"
        )
    return args


async def _main() -> int:
    args = _args()
    if (args.input_cost_per_million is None) != (
        args.output_cost_per_million is None
    ):
        raise SystemExit(
            "cost estimation requires both --input-cost-per-million and "
            "--output-cost-per-million (or both matching env vars)"
        )
    if os.environ.get("RUN_AGENTIC_EVALS") != "1":
        raise SystemExit(
            "Refusing real model calls: set RUN_AGENTIC_EVALS=1 after confirming "
            "the configured provider may receive synthetic QMS prompts/evidence."
        )
    load_dotenv(ROOT / ".env")
    selected = [
        case
        for case in CASES
        if (not args.category or case.category in args.category)
        and (not args.case_ids or case.id in args.case_ids)
    ]
    if args.limit is not None:
        selected = selected[: args.limit]
    if not selected:
        raise SystemExit("no cases selected")

    from agent.core import make_agent
    from agent.tools import get_store

    store = get_store()
    agent = make_agent(args.model)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output = args.out or ROOT / "evals" / "reports" / stamp
    results = await run_suite(
        agent,
        selected,
        model=args.model,
        store=store,
        concurrency=args.concurrency,
        timeout_seconds=args.timeout,
        operational_attempts=args.operational_attempts,
        checkpoint_path=output / "runs.jsonl",
        input_cost_per_million=args.input_cost_per_million,
        output_cost_per_million=args.output_cost_per_million,
    )
    summary = write_report(
        results,
        output,
        model=args.model,
        runs_already_written=True,
        expected_cases=len(selected),
        case_set=selected,
        input_cost_per_million=args.input_cost_per_million,
        output_cost_per_million=args.output_cost_per_million,
    )
    print(f"report: {output}")
    print(
        f"strict pass: {summary['passed']}/{summary['selected_cases']} "
        f"({summary['pass_rate']:.1%})  |  tiered pass: "
        f"{summary['tiered_passed']}/{summary['selected_cases']} "
        f"({summary['tiered_pass_rate']:.1%}), mean={summary['mean_score']:.3f}"
    )
    tiers = summary.get("severity_totals") or {}
    print("  " + "  ".join(
        f"{t}={v[0]}/{v[1]}={100 * v[0] / v[1]:.1f}%" if v[1] else f"{t}=n/a"
        for t, v in tiers.items()))
    return 0 if summary["passed"] == len(selected) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
