"""Who is speaking, and about what — the context every traced LLM call carries.

``core/backends/trace.py`` records the raw call (messages in, response out).
This module records *whose* call it was. Agents and workflows push a step onto
a context variable; every LLM call made inside that block is attributed to it.
That is the difference between a trace file (a pile of prompts) and a
**conversation** (a readable exchange between named agents, in workflow order).

    with trace_step(run="kingsway-2026-07-24", stage="extract",
                    agent="DiscoveryExtractor", artifact="kickoff.vtt"):
        await extractor.extract(...)          # every call inside is attributed

Nesting merges: an inner ``trace_step(agent=...)`` keeps the outer stage and
artifact. That is how the workflow names the stage once and each agent names
itself, without either knowing about the other.

Async-safe by construction (``contextvars``) so concurrently-processed
artifacts never cross-contaminate. Costs one contextvar read per call when
tracing is off.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from typing import Iterator

#: Run identifier fallback, so a whole script can be tagged without threading
#: a ``run=`` through every workflow call. ``trace_step(run=...)`` wins.
RUN_ID_ENV = "DP_RUN_ID"


@dataclass(frozen=True)
class TraceStep:
    """The 'who / where' of a traced LLM call. All fields optional."""

    run: str | None = None
    agent: str | None = None
    stage: str | None = None
    artifact: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


_EMPTY = TraceStep()
_current: ContextVar[TraceStep] = ContextVar("dp_trace_step", default=_EMPTY)


def current_step() -> TraceStep:
    """The step in force for the calling task, with the env run-id fallback."""
    step = _current.get()
    if step.run is None:
        env_run = os.environ.get(RUN_ID_ENV)
        if env_run:
            return replace(step, run=env_run)
    return step


@contextmanager
def trace_step(
    *,
    run: str | None = None,
    agent: str | None = None,
    stage: str | None = None,
    artifact: str | None = None,
) -> Iterator[TraceStep]:
    """Attribute every traced LLM call in this block. Unset fields inherit."""
    parent = _current.get()
    step = TraceStep(
        run=run if run is not None else parent.run,
        agent=agent if agent is not None else parent.agent,
        stage=stage if stage is not None else parent.stage,
        artifact=artifact if artifact is not None else parent.artifact,
    )
    token = _current.set(step)
    try:
        yield step
    finally:
        _current.reset(token)
