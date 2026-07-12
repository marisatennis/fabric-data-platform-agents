"""Workflow / agent guard rails.

Three opt-in safety nets:

1. ``BudgetTracker``  — abort the workflow if a token-count or wall-clock
   budget is exceeded.

2. ``StallDetector``  — abort the workflow if two iterations propose a
   structurally identical fix (i.e. the loop is going in circles).

3. ``HITLGate``       — pause the LLM call and ask the operator to
   confirm before any agent in ``HITL_REQUIRE_APPROVAL`` runs.
   Useful before destructive actions (PR creation, notebook execution).

All three are off-by-default; they only engage when the relevant env vars
are set (or when a workflow explicitly configures them in code).
"""

from __future__ import annotations

import hashlib
import os
import sys
import time
from collections import deque


# =============================================================================
# 1. Token + wall-clock budget
# =============================================================================


class BudgetTracker:
    """Tracks cumulative tokens + wall-clock for a workflow.

    Defaults are generous; override via env vars or constructor args.

        AGENT_MAX_TOKENS    (default 2,000,000)
        AGENT_MAX_SECONDS   (default 1800 = 30 min)
    """

    def __init__(
        self,
        max_tokens: int | None = None,
        max_seconds: float | None = None,
    ):
        self.max_tokens = max_tokens if max_tokens is not None else int(
            os.environ.get("AGENT_MAX_TOKENS", "2000000")
        )
        self.max_seconds = max_seconds if max_seconds is not None else float(
            os.environ.get("AGENT_MAX_SECONDS", "1800")
        )
        self._start = time.monotonic()
        self._tokens = 0

    def add_tokens(self, n: int) -> None:
        self._tokens += max(0, int(n))

    @property
    def tokens(self) -> int:
        return self._tokens

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self._start

    def reason_to_abort(self) -> str | None:
        """Return human-readable abort reason if any budget is exceeded, else None."""
        if self._tokens > self.max_tokens:
            return f"token budget exceeded: {self._tokens:,} > {self.max_tokens:,}"
        if self.elapsed_seconds > self.max_seconds:
            return (
                f"wall-clock budget exceeded: "
                f"{self.elapsed_seconds:.0f}s > {self.max_seconds:.0f}s"
            )
        return None


# =============================================================================
# 2. Stall detector (loop-going-in-circles)
# =============================================================================


class StallDetector:
    """Watches the last N artifacts for duplicates.

    Push the canonical form of each iteration's proposal (the regenerated
    YAML or the debug-engineer's fix). If we see the same hash twice within
    the window, the loop is not making progress — return True from ``push``
    so the workflow can abort.
    """

    def __init__(self, window: int = 3):
        self._hashes: deque[str] = deque(maxlen=window)

    def push(self, content: str) -> bool:
        """Record content; return True if stalled (duplicate seen)."""
        if not content:
            return False
        h = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
        stalled = h in self._hashes
        self._hashes.append(h)
        return stalled


# =============================================================================
# 3. Human-in-the-loop gate
# =============================================================================


def _agents_requiring_approval() -> set[str]:
    """Read HITL_REQUIRE_APPROVAL env (comma-separated agent names)."""
    raw = os.environ.get("HITL_REQUIRE_APPROVAL", "")
    return {a.strip() for a in raw.split(",") if a.strip()}


def hitl_gate(agent_hint: str) -> None:
    """Block on operator approval if the current agent is in the HITL list.

    Approval mechanism:
      - If stdin is a TTY: interactive prompt (y/n/skip)
      - If stdin is NOT a TTY (e.g. running under uvicorn): no-op
        (the production HITL path is the Foundry threads pattern, not
        terminal stdin)

    Raises:
        RuntimeError: if operator denies (typed 'n' or anything not 'y').
    """
    required = _agents_requiring_approval()
    if not required:
        return
    if not any(agent in agent_hint for agent in required):
        return
    if not sys.stdin.isatty():
        # Production / webhook context — skip silently. HITL there happens
        # via Foundry threads, not stdin.
        return
    matched = next(a for a in required if a in agent_hint)
    print(
        f"\n┌── HITL APPROVAL REQUIRED ──────────────────────────────────────",
        file=sys.stderr,
    )
    print(f"│ Agent about to run: {matched}", file=sys.stderr)
    print(f"│ Agent hint: {agent_hint[:120]}", file=sys.stderr)
    print(
        f"│ Approve? [y]es / [n]o / [s]kip-this-agent : ",
        end="",
        file=sys.stderr,
    )
    sys.stderr.flush()
    try:
        answer = input().strip().lower()
    except (EOFError, KeyboardInterrupt):
        raise RuntimeError(f"HITL: operator aborted before {matched}")
    if answer in ("y", "yes"):
        print("│ → approved\n", file=sys.stderr)
        return
    if answer in ("s", "skip"):
        print("│ → skip (treat as denied — agent will not run)\n", file=sys.stderr)
        raise RuntimeError(f"HITL: operator skipped {matched}")
    raise RuntimeError(f"HITL: operator denied {matched}")
