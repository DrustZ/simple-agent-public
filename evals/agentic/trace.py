"""Complete callback-based trajectory capture, including nested deep-agent tools."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

from evals.agentic.schema import ToolEvent
from evals.agentic.scoring import parse_tool_output


def _string(value: Any) -> str:
    if isinstance(value, str):
        return value
    if hasattr(value, "content"):
        return _string(value.content)
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError:
        return str(value)


def _tool_args(input_str: str, inputs: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(inputs, dict):
        return inputs
    try:
        parsed = json.loads(input_str)
        return parsed if isinstance(parsed, dict) else {"input": parsed}
    except (json.JSONDecodeError, TypeError):
        return {"input": input_str}


def _walk_citations(value: Any):
    if isinstance(value, dict):
        if {"doc_id", "locator"} <= set(value) and ("rev" in value or "revision" in value):
            yield value
        for child in value.values():
            yield from _walk_citations(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_citations(child)


def _turn_index(metadata: dict[str, Any] | None) -> int | None:
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("turn_index")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class EvalTraceHandler(BaseCallbackHandler):
    """Collect tool calls/results without serializing full sensitive tool output."""

    def __init__(self) -> None:
        self.events: list[ToolEvent] = []
        self.observed_citations: list[dict[str, Any]] = []
        self._pending: dict[str, tuple[ToolEvent, float]] = {}
        self._lock = threading.Lock()

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id,
        parent_run_id=None,
        inputs: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs,
    ) -> None:
        name = serialized.get("name") or serialized.get("id", ["unknown"])[-1]
        event = ToolEvent(
            name=str(name),
            args=_tool_args(input_str, inputs),
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            turn_index=_turn_index(metadata),
        )
        with self._lock:
            self.events.append(event)
            self._pending[str(run_id)] = (event, time.perf_counter())

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id,
        parent_run_id=None,
        metadata: dict[str, Any] | None = None,
        **kwargs,
    ) -> None:
        raw = _string(output)
        parsed = parse_tool_output(raw)
        with self._lock:
            pending = self._pending.pop(str(run_id), None)
            if pending:
                event, started = pending
            else:
                event = ToolEvent(
                    name=str(kwargs.get("name") or "unknown"),
                    args={},
                    run_id=str(run_id),
                    parent_run_id=str(parent_run_id) if parent_run_id else None,
                    turn_index=_turn_index(metadata),
                )
                self.events.append(event)
                started = time.perf_counter()
            event.output = parsed
            event.latency_ms = (time.perf_counter() - started) * 1000
            event.output_hash = "sha256:" + hashlib.sha256(raw.encode()).hexdigest()[:16]
            event.output_preview = raw[:600]
            if isinstance(parsed, dict) and parsed.get("error"):
                event.error = f"StructuredToolError: {parsed['error']}"[:1000]
            self.observed_citations.extend(dict(c) for c in _walk_citations(parsed))

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id,
        parent_run_id=None,
        metadata: dict[str, Any] | None = None,
        **kwargs,
    ) -> None:
        with self._lock:
            pending = self._pending.pop(str(run_id), None)
            if pending:
                event, started = pending
            else:
                event = ToolEvent(
                    name=str(kwargs.get("name") or "unknown"),
                    args={},
                    run_id=str(run_id),
                    parent_run_id=str(parent_run_id) if parent_run_id else None,
                    turn_index=_turn_index(metadata),
                )
                self.events.append(event)
                started = time.perf_counter()
            event.error = f"{type(error).__name__}: {error}"[:1000]
            event.latency_ms = (time.perf_counter() - started) * 1000
