"""Opt-in FastAPI SSE E2E against a real model provider.

This is deliberately separate from the deterministic server tests.  It sends
one synthetic MedAI QMS question plus retrieved synthetic corpus fragments to
the configured provider and crosses the complete production boundary:

    POST /chat/stream -> FastAPI SSE -> production agent/model -> corpus tool
    -> tool result -> grounded final answer -> done

Ordinary pytest runs MUST NOT spend provider tokens.  Run this test only with
explicit authorization::

    RUN_LIVE_PROVIDER_E2E=1 \
      EVAL_MODEL=anthropic:claude-sonnet-5 \
      uv run pytest evals/test_live_provider_server_e2e.py -v -s
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from typing import Any

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

import agent.server as server


LIVE_GATE = "RUN_LIVE_PROVIDER_E2E"
DEFAULT_MODEL = "anthropic:claude-sonnet-5"

pytestmark = [
    pytest.mark.live_provider_e2e,
    pytest.mark.skipif(
        os.environ.get(LIVE_GATE) != "1",
        reason=(
            "real-provider FastAPI SSE E2E; set "
            f"{LIVE_GATE}=1 only after external-data/provider authorization"
        ),
    ),
]


def _events(response) -> list[dict[str, Any]]:
    """Decode the data-only SSE protocol while consuming the stream."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for line in response.iter_lines():
        if line.startswith("data: "):
            event = json.loads(line.removeprefix("data: "))
            assert isinstance(event, dict)
            events.append(event)
    return events


def _walk_citations(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        if {"doc_id", "rev", "locator"} <= value.keys():
            yield value
        for child in value.values():
            yield from _walk_citations(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_citations(child)


def _event_index(events: list[dict[str, Any]], event: dict[str, Any]) -> int:
    return next(i for i, candidate in enumerate(events) if candidate is event)


def test_real_provider_crosses_fastapi_sse_agent_tools_and_grounded_final():
    """One high-signal, low-volume production-path canary.

    The question gives the expected document locator intentionally: this test
    measures system integration and evidence transport, not retrieval recall
    (the 120-case agentic suite covers retrieval/reasoning quality separately).
    """
    load_dotenv()
    model = os.environ.get("EVAL_MODEL", DEFAULT_MODEL)
    if model.startswith("anthropic:") and not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.fail(
            f"{LIVE_GATE}=1 authorized a live Anthropic call, but "
            "ANTHROPIC_API_KEY is not configured"
        )

    # Force this test through the real factory even if another in-process test
    # previously populated the server's small per-model agent cache.
    server._agent.cache_clear()
    try:
        with TestClient(server.app) as client:
            with client.stream(
                "POST",
                "/chat/stream",
                json={
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": (
                            "Use the corpus tools; do not answer from memory. "
                            "Call read_passages with doc_id VVPR-P01-156, rev B, "
                            "and locator t:10:r:4. For the 80 kV / 0.04 mAs row, "
                            "report the exact coefficient of variation and the "
                            "Pass/Fail result. Cite the exact row inline and end "
                            "with a Sources section."
                        ),
                    }],
                },
            ) as response:
                events = _events(response)
    finally:
        server._agent.cache_clear()

    assert events, "SSE stream returned no events"
    assert events[0] == {"type": "status", "state": "thinking"}
    assert events[-1] == {"type": "done"}
    assert not [event for event in events if event.get("type") == "error"]

    calls = [event for event in events if event.get("type") == "tool_call"]
    results = [event for event in events if event.get("type") == "tool_result"]
    finals = [event for event in events if event.get("type") == "final"]
    assert calls, "real agent emitted no tool_call event"
    assert results, "real agent emitted no tool_result event"
    assert len(finals) == 1, f"expected one final event, got {len(finals)}"

    call_by_id = {event.get("call_id"): event for event in calls}
    assert None not in call_by_id and "" not in call_by_id
    assert len(call_by_id) == len(calls), "tool call IDs must be unique"
    for result in results:
        call_id = result.get("call_id")
        assert call_id in call_by_id, f"orphan tool result call_id={call_id!r}"
        assert result.get("name") == call_by_id[call_id].get("name")
        assert _event_index(events, call_by_id[call_id]) < _event_index(events, result)

    reads = [
        call for call in calls
        if call.get("name") == "read_passages"
        and call.get("args", {}).get("doc_id") == "VVPR-P01-156"
        and call.get("args", {}).get("rev") == "B"
        and call.get("args", {}).get("locator") == "t:10:r:4"
    ]
    assert reads, "agent did not execute the requested exact evidence read"
    read_call = reads[-1]
    read_result = next(
        result for result in results
        if result.get("call_id") == read_call.get("call_id")
    )
    evidence = json.loads(read_result["content"])
    assert "0.012366083" in read_result["content"]
    assert re.search(r'"text":\s*"Pass"', read_result["content"])
    assert any(
        citation.get("doc_id") == "VVPR-P01-156"
        and citation.get("rev") == "B"
        and citation.get("locator") == "t:10:r:4"
        and "0.012366083" in citation.get("evidence_span", "")
        for citation in _walk_citations(evidence)
    ), "tool result lost the exact structured evidence citation"

    final_event = finals[0]
    final = final_event.get("content", "")
    assert final.strip()
    assert "0.012366083" in final
    assert re.search(r"\bPass\b", final, re.IGNORECASE)
    assert re.search(
        r"\[VVPR-P01-156 Rev B,\s*t:10:r:4\]", final,
    ), final
    assert re.search(r"(?im)^#{1,6}\s+Sources\s*$", final), final
    assert _event_index(events, read_result) < _event_index(events, final_event)
    assert any(
        event.get("type") == "status" and event.get("state") == "writing"
        and _event_index(events, event) < _event_index(events, final_event)
        for event in events
    )
