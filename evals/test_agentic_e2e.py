"""100 real production-agent cases; explicitly gated because they call an LLM."""

from __future__ import annotations

import json
import os

import pytest
from dotenv import load_dotenv

from evals.agentic.cases import CASES
from evals.agentic.runner import run_case
from evals.agentic.scoring import score_run


pytestmark = [
    pytest.mark.llm,
    pytest.mark.agentic_e2e,
    # The session-scoped production agent owns async provider clients. Keep all
    # 100 parametrized cases on one loop instead of closing/recreating a loop
    # around the same client between cases.
    pytest.mark.asyncio(loop_scope="session"),
]


@pytest.fixture(scope="session")
def eval_model():
    return os.environ.get("EVAL_MODEL", "anthropic:claude-sonnet-5")


@pytest.fixture(scope="session")
def production_agent(eval_model):
    load_dotenv()
    from agent.core import make_agent

    return make_agent(eval_model)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
async def test_agentic_case(case, production_agent, eval_model, store):
    run = await run_case(
        production_agent,
        case,
        model=eval_model,
        store=store,
        timeout_seconds=float(os.environ.get("EVAL_TIMEOUT_SECONDS", "90")),
    )
    score = score_run(case, run, store)
    assert score.passed, json.dumps(
        {
            "case": case.id,
            "score": score.as_dict(),
            "answer": run.final_answer,
            "tools": [event.name for event in run.tool_events],
            "error": run.error,
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )
