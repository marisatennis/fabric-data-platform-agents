"""Append-only JSONL tracing for every LLM backend call.

If the `CLAUDE_TRACE_DIR` env var is set, every `call_model` invocation
(success or failure) appends one line to `<dir>/trace-<pid>.jsonl`.

The trace captures the full messages payload, model id, normalised
response, token usage, and a best-effort agent identifier extracted from
the system prompt. Off by default; zero overhead when the env var is unset.

Tail with:
    tail -f $CLAUDE_TRACE_DIR/trace-*.jsonl
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _agent_hint(messages: list[dict[str, Any]]) -> str:
    """Best-effort extract of the agent's name from its system prompt."""
    for m in messages:
        if m.get("role") != "system":
            continue
        content = m.get("content")
        if isinstance(content, str):
            first_line = content.strip().split("\n", 1)[0]
            return first_line[:160]
    return ""


def trace_call(
    *,
    provider: str,
    model: str | None,
    messages: list[dict[str, Any]],
    tools: list[dict] | None = None,
    response: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Append one call entry to the trace file (if CLAUDE_TRACE_DIR is set)."""
    trace_dir = os.environ.get("CLAUDE_TRACE_DIR")
    if not trace_dir:
        return
    try:
        Path(trace_dir).mkdir(parents=True, exist_ok=True)
        path = Path(trace_dir) / f"trace-{os.getpid()}.jsonl"
        entry = {
            "ts": time.time(),
            "provider": provider,
            "model": model,
            "agent": _agent_hint(messages),
            "tool_count": len(tools) if tools else 0,
            "messages": messages,
            "response": response,
            "error": error,
        }
        with path.open("a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        # Tracing must never break the actual call.
        pass
