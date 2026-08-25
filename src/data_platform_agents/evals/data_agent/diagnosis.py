"""Data-agent diagnosis — hypotheses for a failing build (#59011 / DA3, B5).

When a deterministic gate fails, "expected 645, got 754" tells you *that*
something is wrong, not *why*. A data agent grounded on the built layers is good
at the *why*: "which SKUs are duplicated, and which orders do they touch?" This
module turns a failure symptom into targeted natural-language questions, asks a
published data agent, and returns its answers as **hypotheses** for the
DebugEngineer.

It is the non-deterministic *diagnosis* counterpart to the deterministic gates:
an LLM answers, so a hypothesis is a lead to investigate, never a verdict. It
pairs with the Spark-traceback context (#58357): the traceback says where the
build broke, the data agent says what in the data made it break.

Decoupled by design — depends only on the ``DataAgentClient`` protocol, so it is
exercised in tests with a fake client and never needs live Fabric. A caller
(the workflow / Observer) runs it when a published agent is configured for the
engagement and drops the hypotheses into the DebugEngineer's context; the
DebugEngineer only reads them, staying offline-testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .client import DataAgentClient

SymptomKind = Literal["row_fanout", "orphan_fks", "duplicate_keys", "dq_failed", "generic"]


@dataclass
class Symptom:
    """A build failure to investigate against the built data."""

    kind: SymptomKind
    table: str
    detail: str = ""                       # e.g. "754 rows, expected 645"
    columns: list[str] = field(default_factory=list)  # natural keys / FK cols
    related_table: str = ""                # e.g. the dimension an FK points at


@dataclass
class Hypothesis:
    """One diagnostic question and the data agent's answer to it."""

    question: str
    finding: str
    query: str | None = None               # the SQL/DAX the agent generated, if any


def questions_for(symptom: Symptom) -> list[str]:
    """The targeted questions to put to the data agent for a symptom.

    Deliberately specific and answer-shaped — the agent should return concrete
    offending values (keys, ids), not prose — so a hypothesis is actionable.
    """
    t = symptom.table
    cols = ", ".join(symptom.columns) or "the natural key"
    if symptom.kind == "row_fanout":
        return [
            f"In the {t} table, which values of {cols} appear more than once? "
            f"List the duplicated values and how many rows each has.",
            f"How many rows in {t} are duplicates on {cols}?",
        ]
    if symptom.kind == "duplicate_keys":
        return [f"Which {cols} values are duplicated in the {t} table? List them."]
    if symptom.kind == "orphan_fks":
        dim = symptom.related_table or "the referenced dimension"
        return [
            f"Which {cols} values in {t} have no matching row in {dim}? "
            f"List the unmatched values.",
        ]
    if symptom.kind == "dq_failed":
        return [f"Investigate this data-quality issue in {t}: {symptom.detail}. "
                f"What in the data explains it? Give specific offending values."]
    return [f"Investigate {t}: {symptom.detail}. What looks anomalous in the data?"]


class DataAgentDiagnoser:
    """Ask a published data agent to explain a build failure. Advisory only."""

    def __init__(self, client: DataAgentClient):
        self.client = client

    async def diagnose(self, symptom: Symptom) -> list[Hypothesis]:
        """Return the agent's hypotheses for a symptom (empty if it can't answer).

        Never raises on a failed/empty answer — a diagnosis that comes back
        blank is a non-event, not a failure; the DebugEngineer proceeds with
        whatever else it has.
        """
        out: list[Hypothesis] = []
        for q in questions_for(symptom):
            ans = await self.client.ask(q)
            if ans.ok and (ans.text or "").strip():
                out.append(Hypothesis(question=q, finding=ans.text.strip(),
                                      query=ans.query))
        return out


def render_hypotheses(hypotheses: list[Hypothesis]) -> str:
    """Format hypotheses for the DebugEngineer prompt's Data Investigation
    section. Empty string when there are none (so the section is omitted)."""
    if not hypotheses:
        return ""
    lines = []
    for h in hypotheses:
        lines.append(f"- Q: {h.question}\n  A: {h.finding}")
        if h.query:
            lines.append(f"  (query: {h.query})")
    return "\n".join(lines)
