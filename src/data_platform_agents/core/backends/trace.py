"""Append-only JSONL tracing for every LLM backend call.

If the `CLAUDE_TRACE_DIR` env var is set, every `call_model` invocation
(success or failure) appends one line to `<dir>/trace-<pid>.jsonl`.

The trace captures the full messages payload, model id, normalised
response, token usage, latency, and — via `core.trace_context` — **who was
speaking**: the run, the workflow stage, the agent, and the artifact under
discussion. That attribution is what lets `web/transcript.py` replay a run as
a conversation instead of a pile of prompts.

Off by default; one env lookup when the var is unset.

Tail with:
    tail -f $CLAUDE_TRACE_DIR/trace-*.jsonl

Compile into the website's conversation view with:
    python web/transcript.py $CLAUDE_TRACE_DIR --run-id <id>
"""

from __future__ import annotations

import itertools
import json
import os
import time
from pathlib import Path
from typing import Any

from ..trace_context import current_step

TRACE_DIR_ENV = "CLAUDE_TRACE_DIR"

#: Per-process call counter. Timestamps alone can't order two calls that land
#: in the same millisecond, and the conversation view is order-sensitive.
_seq = itertools.count(1)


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
    duration_ms: int | None = None,
) -> None:
    """Append one call entry to the trace file (if CLAUDE_TRACE_DIR is set)."""
    trace_dir = os.environ.get(TRACE_DIR_ENV)
    if not trace_dir:
        return
    try:
        step = current_step()
        Path(trace_dir).mkdir(parents=True, exist_ok=True)
        path = Path(trace_dir) / f"trace-{os.getpid()}.jsonl"
        entry = {
            "seq": next(_seq),
            "pid": os.getpid(),
            "ts": time.time(),
            "duration_ms": duration_ms,
            "provider": provider,
            "model": model,
            # Declared attribution (workflow / agent scope) — authoritative.
            "run": step.run,
            "stage": step.stage,
            "agent": step.agent,
            "artifact": step.artifact,
            # Fallback attribution: the first line of the system prompt. Kept
            # even when `agent` is set — it identifies the persona the model
            # was actually handed, which is a useful cross-check.
            "agent_hint": _agent_hint(messages),
            "tool_count": len(tools) if tools else 0,
            "tools": [t.get("name") for t in tools if isinstance(t, dict)] if tools else [],
            "messages": messages,
            "response": response,
            "error": error,
        }
        with path.open("a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        # Tracing must never break the actual call.
        pass
