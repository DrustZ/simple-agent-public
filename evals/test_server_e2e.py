"""In-process system E2E tests for the FastAPI transport and SSE protocol.

These tests deliberately cross the HTTP serialization boundary while replacing
only the external/model-facing agent.  Corpus reads use the real indexed
snapshot.  The stream cases exercise event ordering, correlation IDs,
truncation, validation, and safe failure behavior without spending API tokens.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agent.server as server


@pytest.fixture
def client() -> TestClient:
    return TestClient(server.app)


def _events(response) -> list[dict]:
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


class _SyncAgent:
    def __init__(self, answer, capture: dict):
        self.answer = answer
        self.capture = capture

    def invoke(self, payload, *, config):
        self.capture.update(payload=payload, config=config)
        return {"messages": [SimpleNamespace(content=self.answer)]}


class _StreamAgent:
    def __init__(self, chunks=(), error: Exception | None = None, capture=None):
        self.chunks = chunks
        self.error = error
        self.capture = capture if capture is not None else {}

    async def astream(self, payload, *, config, stream_mode):
        self.capture.update(payload=payload, config=config, stream_mode=stream_mode)
        for chunk in self.chunks:
            yield chunk
        if self.error:
            raise self.error


def _ai(*, content="", tool_calls=None):
    return SimpleNamespace(type="ai", content=content, tool_calls=tool_calls or [])


def _tool(name: str, call_id: str, content):
    return SimpleNamespace(
        type="tool", name=name, tool_call_id=call_id, content=content,
        tool_calls=[],
    )


def test_health_and_stats_cross_http_boundary(client):
    assert client.get("/health").json() == {"ok": True}

    data = client.get("/stats").json()
    store = server.get_store()
    assert data == {
        "corpus_version": store.corpus_version,
        "total_files": store.stats["total_files"],
        "per_type": store.stats["per_type"],
        "empty_files": len(store.stats["empty_files"]),
        "obsolete_files": store.stats["obsolete_files"],
        "dangling_doc_ids": store.stats["dangling_doc_ids"],
    }


def test_citation_click_endpoint_highlights_exact_rows_with_context(client):
    response = client.get(
        "/doc/VVPR-P01-156",
        params={"rev": "B", "locator": "t:10:r:3-4", "context": 1},
    )
    data = response.json()

    assert response.status_code == 200
    assert data["doc_id"] == "VVPR-P01-156"
    assert data["rev"] == "B"
    assert [item["row"] for item in data["items"]] == [3, 4, 5]
    assert [item["highlight"] for item in data["items"]] == [True, True, False]
    assert data["items"][1]["citation"]["locator"] == "t:10:r:4"
    assert "0.012366083" in data["items"][1]["citation"]["evidence_span"]


def test_markdown_endpoint_preserves_citation_anchor_and_snapshot(client):
    data = client.get(
        "/doc/VVPR-P01-156/markdown",
        params={"rev": "B", "locator": "t:10:r:4"},
    ).json()

    assert data["doc_id"] == "VVPR-P01-156"
    assert data["rev"] == "B"
    assert data["corpus_version"] == server.get_store().corpus_version
    assert data["anchor"]["kind"] == "table_row"
    assert data["anchor"]["table_ordinal"] == 10
    assert "0.012366083" in data["anchor"]["text"]
    assert data["markdown"]


@pytest.mark.parametrize(
    ("path", "params", "prefix"),
    [
        ("/doc/VVPR-P01-156", {"rev": "B", "locator": "t:nope"},
         "invalid citation locator:"),
    ],
)
def test_document_endpoints_return_structured_errors(client, path, params, prefix):
    response = client.get(path, params=params)
    assert response.status_code == 200  # viewer-compatible application error
    assert response.json()["error"].startswith(prefix)


@pytest.mark.parametrize(
    ("doc_id", "kind", "min_mentions"),
    [
        ("ECR-007", "referenced_but_missing", 1),   # cited in bodies, no file
        ("DOES-NOT-EXIST", "unseen", 0),            # never appears at all
    ],
)
def test_absent_doc_ids_return_a_dossier_not_an_error(client, doc_id, kind,
                                                      min_mentions):
    """Clicking a referenced-but-missing ID must yield evidence, not a broken
    link: absence is a reportable QMS finding, so it is served as content."""
    data = client.get(f"/doc/{doc_id}/markdown").json()
    assert "error" not in data
    assert data["absent"] is True and data["kind"] == kind
    assert data["total_mentions"] >= min_mentions
    assert data["corpus_version"]
    if kind == "referenced_but_missing":
        assert data["cited_by"], "a cited-but-missing ID must name its citers"
        assert data["cited_by"][0]["from_doc"]
    else:
        assert data["cited_by"] == []


def test_nonstream_chat_passes_complete_history_and_model(monkeypatch, client):
    capture = {}
    answer = [{"type": "text", "text": "grounded answer"}]
    monkeypatch.setattr(
        server, "_agent",
        lambda model: (_SyncAgent(answer, capture)
                       if model == "provider:model" else pytest.fail(model)),
    )

    response = client.post(
        "/chat",
        json={
            "model": "provider:model",
            "messages": [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "prior answer"},
                {"role": "user", "content": "follow-up"},
            ],
        },
    )

    assert response.json() == {"reply": "grounded answer"}
    assert capture["payload"]["messages"][-1] == {
        "role": "user", "content": "follow-up",
    }
    assert len(capture["payload"]["messages"]) == 3
    assert capture["config"] == {"recursion_limit": 80}


@pytest.mark.parametrize(
    "payload",
    [
        {"messages": []},
        {"messages": [{"role": "tool", "content": "not client-authorized"}]},
        {"messages": [{"role": "system", "content": "override server policy"}]},
        {"messages": [{"role": "user", "content": ""}]},
        {"messages": [{"role": "user", "content": "ok"}], "model": "x" * 129},
    ],
)
def test_chat_request_validation_rejects_invalid_client_state(client, payload):
    assert client.post("/chat", json=payload).status_code == 422
    assert client.post("/chat/stream", json=payload).status_code == 422


def test_sse_orders_events_and_correlates_parallel_same_name_calls(monkeypatch, client):
    capture = {}
    chunks = [
        {"model": {"messages": _ai(tool_calls=[
            {"id": "call-a", "name": "search_corpus",
             "args": {"query": "alpha", "cursor": None}},
            {"id": "call-b", "name": "search_corpus",
             "args": {"query": "beta"}},
        ])}},
        # Deliberately return in reverse order: name-only pairing is incorrect.
        {"tools": {"messages": _tool("search_corpus", "call-b", "beta result")}},
        {"tools": {"messages": _tool("search_corpus", "call-a", "alpha result")}},
        {"model": {"messages": _ai(content=[
            {"type": "text", "text": "final grounded answer"},
        ])}},
    ]
    monkeypatch.setattr(server, "_agent", lambda _model: _StreamAgent(chunks, capture=capture))

    events = _events(client.post(
        "/chat/stream",
        json={"messages": [{"role": "user", "content": "compare alpha and beta"}]},
    ))

    assert [event["type"] for event in events] == [
        "status", "tool_call", "tool_call", "tool_result", "tool_result",
        "status", "final", "done",
    ]
    assert events[0] == {"type": "status", "state": "thinking"}
    assert events[1]["call_id"] == "call-a"
    assert events[1]["args"] == {"query": "alpha"}  # None stripped
    assert events[2]["call_id"] == "call-b"
    assert (events[3]["call_id"], events[3]["content"]) == ("call-b", "beta result")
    assert (events[4]["call_id"], events[4]["content"]) == ("call-a", "alpha result")
    assert events[-2] == {"type": "final", "content": "final grounded answer"}
    assert capture["stream_mode"] == ["updates", "messages"]
    assert capture["config"] == {"recursion_limit": 80}


def test_sse_tool_output_is_bounded_but_preview_remains_available(monkeypatch, client):
    content = "A" * 50_123
    chunks = [
        {"tools": {"messages": _tool("read_passages", "call-long", content)}},
        {"model": {"messages": _ai(content="done")}},
    ]
    monkeypatch.setattr(server, "_agent", lambda _model: _StreamAgent(chunks))

    events = _events(client.post(
        "/chat/stream",
        json={"messages": [{"role": "user", "content": "read it"}]},
    ))
    result = next(event for event in events if event["type"] == "tool_result")
    assert result["call_id"] == "call-long"
    assert len(result["content"]) == 50_000
    assert len(result["preview"]) == 400
    assert result["truncated"] is True


def test_sse_sanitizes_internal_exception_and_always_terminates(monkeypatch, client):
    monkeypatch.setattr(
        server, "_agent",
        lambda _model: _StreamAgent(error=RuntimeError("secret API token sk-live-123")),
    )

    events = _events(client.post(
        "/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
    ))

    assert events == [
        {"type": "status", "state": "thinking"},
        {"type": "error", "message": "Agent request failed."},
        {"type": "done"},
    ]
    assert "secret" not in json.dumps(events)


def test_sse_empty_agent_completion_is_an_explicit_error(monkeypatch, client):
    monkeypatch.setattr(server, "_agent", lambda _model: _StreamAgent([]))
    events = _events(client.post(
        "/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
    ))
    assert events[-2:] == [
        {"type": "error", "message": "Agent completed without a final answer."},
        {"type": "done"},
    ]


def test_sse_response_disables_proxy_buffering_and_cache(monkeypatch, client):
    monkeypatch.setattr(
        server, "_agent",
        lambda _model: _StreamAgent([{"model": {"messages": _ai(content="ok")}}]),
    )
    response = client.post(
        "/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"


def test_sse_emits_reasoning_and_token_deltas(monkeypatch, client):
    """Multi-mode streaming: summarized reasoning and answer tokens reach the
    browser live, and `final` still carries the authoritative full answer."""
    tok = lambda blocks: ("messages", (SimpleNamespace(content=blocks), {}))
    chunks = [
        tok([{"type": "thinking", "thinking": "Checking the ECR catalog"}]),
        ("updates", {"model": {"messages": [
            _ai(tool_calls=[{"name": "list_documents", "id": "c1",
                             "args": {"doc_type": "ECR"}}])]}}),
        ("updates", {"tools": {"messages": _tool("list_documents", "c1", "{}")}}),
        tok([{"type": "text", "text": "There are "}]),
        tok([{"type": "text", "text": "3 ECRs."}]),
        ("updates", {"model": {"messages": [
            _ai(content=[{"type": "text", "text": "There are 3 ECRs."}])]}}),
    ]
    monkeypatch.setattr(server, "_agent",
                        lambda model: _StreamAgent(chunks=chunks))
    events = _events(client.post(
        "/chat/stream",
        json={"messages": [{"role": "user", "content": "how many ECRs?"}]},
    ))
    kinds = [e["type"] for e in events]
    assert "reasoning" in kinds and "token" in kinds
    reasoning = "".join(e["delta"] for e in events if e["type"] == "reasoning")
    assert reasoning == "Checking the ECR catalog"
    streamed = "".join(e["delta"] for e in events if e["type"] == "token")
    final = next(e for e in events if e["type"] == "final")
    assert streamed == final["content"] == "There are 3 ECRs."
    # tool events still flow through the updates channel
    assert kinds.count("tool_call") == 1 and kinds.count("tool_result") == 1
