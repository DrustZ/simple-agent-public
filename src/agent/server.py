"""FastAPI server: streaming chat (SSE) + corpus stats for the web UI.

Endpoints:
  POST /chat          non-streaming (kept for compatibility)
  POST /chat/stream   SSE: status / tool_call / tool_result / final / done events
  GET  /stats         corpus overview for the UI header
  GET  /health

NOTE (product roadmap, docs/design/extension.md): this dev server is single-
tenant and unauthenticated with permissive CORS — production needs a
request-scoped SearchContext (tenant, principal, entitlements, snapshot,
deadline, trace_id), authN/Z, and per-request agents.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent.citations import (
    finalize_answer,
    observed_in,
    repair_request,
    unsupported_citations,
)
from agent.core import make_agent
from agent.tools import get_store

load_dotenv()

logger = logging.getLogger(__name__)

app = FastAPI()

from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # dev only — see module docstring
    allow_methods=["*"],
    allow_headers=["*"],
)


@lru_cache(maxsize=4)
def _agent(model_str: str | None):
    return make_agent(model_str) if model_str else make_agent()


class Message(BaseModel):
    # The server owns the regulated-domain system prompt.  Clients may replay
    # conversation turns, but cannot inject a competing system instruction.
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1)
    model: str | None = Field(default=None, min_length=1, max_length=128)


def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content or ""


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/stats")
def stats():
    s = get_store()
    return {"corpus_version": s.corpus_version,
            "total_files": s.stats["total_files"],
            "per_type": s.stats["per_type"],
            "empty_files": len(s.stats["empty_files"]),
            "obsolete_files": s.stats["obsolete_files"],
            "dangling_doc_ids": s.stats["dangling_doc_ids"]}


@app.get("/doc/{doc_id}")
def doc(doc_id: str, rev: str | None = None, locator: str | None = None,
        context: int = 8):
    """Document viewer backing citation clicks: returns the cited evidence with
    `highlight: true` on the exact cited rows/blocks plus `context` rows around
    them. No locator -> metadata + section map (+ first page for small docs)."""
    s = get_store()
    try:
        if not locator:
            out = s.read(doc_id, rev=rev)
            if "error" in out and "not a doc ID" in out["error"]:
                return _absence_dossier(doc_id) or out
            return out
        if locator.startswith("t:"):
            parts = locator.split(":")
            tno = int(parts[1])
            if len(parts) >= 4:
                rng = parts[3].split("-")
                a, b = int(rng[0]), int(rng[-1])
            else:
                a, b = 0, 10 ** 9
            hi = b + context if b < 10 ** 9 else 10 ** 9
            out = s.read(doc_id, rev=rev,
                         locator=f"t:{tno}:r:{max(0, a - context)}-{hi}")
            for it in out.get("items", []):
                it["highlight"] = a <= it.get("row", -1) <= b
            return out
        if locator.startswith("b:"):
            n = int(locator.split(":")[1])
            out = s.read(doc_id, rev=rev, cursor=f"b:{max(0, n - 2)}")
            for it in out.get("items", []):
                it["highlight"] = it.get("locator") == f"b:{n}"
            return out
        out = s.read(doc_id, rev=rev, locator=locator.split("#")[0])
        for it in out.get("items", []):
            it["highlight"] = True
        return out
    except (ValueError, KeyError, IndexError) as e:
        return {"error": f"invalid citation locator: {e}"}


def _absence_dossier(doc_id: str) -> dict | None:
    """For an ID with no file, return WHY it has no file and who cites it.

    Hundreds of IDs are referenced in bodies without existing as files (the
    predecessor project, most ECR numbers, several 3P reports). Clicking one
    must not read as a broken link — 'referenced 1023x, never delivered' is a
    real, reportable QMS finding, so serve it as content, not as an error.
    """
    s = get_store()
    t = s.trace(doc_id, direction="in")
    kind = (t.get("target") or {}).get("kind")
    if kind not in ("referenced_but_missing", "unseen"):
        return None
    incoming = t.get("incoming") or []
    return {"doc_id": t.get("id", doc_id), "absent": True, "kind": kind,
            "title": None, "status": None,
            "total_mentions": sum(e.get("mentions", 0) for e in incoming),
            "cited_by": incoming[:50],
            "cited_by_count": len(incoming),
            "note": (t.get("target") or {}).get("note"),
            "corpus_version": s.corpus_version}


@app.get("/doc/{doc_id}/markdown")
def doc_markdown(doc_id: str, rev: str | None = None, locator: str | None = None,
                 window_start: int | None = None):
    """Whole-document rendered-markdown view for the UI: full projection body
    (or a window around the cited location for giant documents), metadata +
    paths, and an anchor for scroll/highlight. IDs that exist only as
    references return an absence dossier instead of an error."""
    try:
        out = get_store().document_markdown(doc_id, rev=rev, locator=locator,
                                            window_start=window_start)
        if "error" in out and "not a doc ID" in out["error"]:
            return _absence_dossier(doc_id) or out
        return out
    except (ValueError, KeyError, IndexError) as e:
        return {"error": f"invalid request: {e}"}


@app.post("/chat")
def chat(req: ChatRequest):
    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    result = _agent(req.model).invoke({"messages": messages},
                                      config={"recursion_limit": 80})
    return {"reply": finalize_answer(_text(result["messages"][-1].content))}


@app.post("/chat/stream")
async def chat_stream(req: ChatRequest):
    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    agent = _agent(req.model)

    def sse(event: dict) -> str:
        return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    def _deltas(token) -> tuple[str, str]:
        """(text_delta, thinking_delta) from one streamed chunk."""
        c = getattr(token, "content", None)
        if isinstance(c, str):
            return c, ""
        if not isinstance(c, list):
            return "", ""
        text = "".join(b.get("text", "") for b in c
                       if isinstance(b, dict) and b.get("type") == "text")
        think = "".join(b.get("thinking", "") for b in c
                        if isinstance(b, dict) and b.get("type") == "thinking")
        return text, think

    async def gen():
        yield sse({"type": "status", "state": "thinking"})
        final, observed = "", []
        try:
            # multi-mode: "updates" gives complete tool calls/results,
            # "messages" gives token-level text + summarized reasoning
            async for chunk in agent.astream(
                    {"messages": messages}, config={"recursion_limit": 80},
                    stream_mode=["updates", "messages"]):
                # multi-mode yields (mode, payload); a single-mode stream (or a
                # test double) yields the bare payload — accept both
                if isinstance(chunk, tuple) and len(chunk) == 2:
                    mode, payload = chunk
                else:
                    mode, payload = "updates", chunk
                if mode == "messages":
                    tok = payload[0] if isinstance(payload, tuple) else payload
                    text_d, think_d = _deltas(tok)
                    if think_d:
                        yield sse({"type": "reasoning", "delta": think_d})
                    if text_d:
                        yield sse({"type": "token", "delta": text_d})
                    continue
                for node, upd in (payload or {}).items():
                    msgs = (upd or {}).get("messages") or []
                    if not isinstance(msgs, list):
                        msgs = [msgs]
                    for msg in msgs:
                        for tc in getattr(msg, "tool_calls", None) or []:
                            yield sse({"type": "tool_call", "name": tc["name"],
                                       "call_id": tc.get("id"),
                                       "args": {k: v for k, v in
                                                (tc.get("args") or {}).items()
                                                if v is not None}})
                        if getattr(msg, "type", "") == "tool":
                            content = _text(msg.content)
                            try:  # bind citations to spans actually returned
                                observed.extend(observed_in(json.loads(content)))
                            except (ValueError, TypeError):
                                pass
                            yield sse({"type": "tool_result",
                                       "name": getattr(msg, "name", node),
                                       "call_id": getattr(msg, "tool_call_id", None),
                                       "content": content[:50_000],
                                       "truncated": len(content) > 50_000,
                                       "preview": content[:400]})
                        elif (getattr(msg, "type", "") == "ai"
                              and not getattr(msg, "tool_calls", None)):
                            text = _text(msg.content)
                            if text.strip():
                                final = text
                                yield sse({"type": "status", "state": "writing"})
            if final.strip():
                answer = finalize_answer(final, observed=observed)
                # Publish-time self-check: never serve a citation to a span
                # this conversation did not open (agent.citations).
                bad = unsupported_citations(answer, get_store(), observed)
                if bad:
                    yield sse({"type": "status", "state": "verifying citations"})
                    fixed = agent.invoke(
                        {"messages": messages + [
                            {"role": "user",
                             "content": repair_request(bad, observed)}]},
                        config={"recursion_limit": 80})
                    answer = finalize_answer(
                        _text(fixed["messages"][-1].content), observed=observed)
                yield sse({"type": "final", "content": answer})
            else:
                yield sse({"type": "error", "message":
                           "Agent completed without a final answer."})
        except Exception:  # keep provider/internal details out of the browser
            logger.exception("streaming agent request failed")
            yield sse({"type": "error", "message": "Agent request failed."})
        yield sse({"type": "done"})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


def main():
    import uvicorn

    uvicorn.run("agent.server:app", host="0.0.0.0", port=8000, reload=True)


if __name__ == "__main__":
    main()
