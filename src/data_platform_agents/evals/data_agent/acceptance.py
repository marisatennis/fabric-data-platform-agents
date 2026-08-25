"""Acceptance testing via a Fabric data agent — the non-deterministic layer.

The deterministic gates prove a table has the right rows and schema. They can't
prove the thing a client actually cares about: **can the question they asked in
discovery be answered from what we built?** A star schema can pass every gate
and still be unsliceable (B6: dimensions built without attributes) or silently
wrong (B7: guest rows dropped, so totals are off).

This harness closes that gap. For each metric in the requirements catalogue it
phrases the business question, asks a data agent grounded on the gold layer,
parses the numeric answer, and compares it to the golden value. The result is a
scored :class:`AcceptanceReport`: how many of the client's stated metrics are
answerable, and how many are *correct*.

It is deliberately additive. A failing acceptance check is a signal to
investigate, cross-checked against the deterministic golden — not a merge gate
on its own (an LLM answered, and it can be wrong or vary). But when it
disagrees with a known golden, something real is off: the model, the data, or
the grounding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from ...discovery.schemas.catalog import Metric, RequirementsCatalog
from .client import DataAgentClient

#: The medallion layers a data agent can be grounded on and tested against.
#: Testing every layer localises where a number goes wrong — bronze proves
#: ingestion fidelity, silver proves the cleaning/dedup transforms (where the
#: planted DQ issues live), gold proves the business metrics. A discrepancy that
#: appears at one layer but not the previous one pins the failing stage.
Layer = Literal["bronze", "silver", "gold"]

#: Default relative tolerance when comparing a parsed answer to a golden value.
#: An LLM may round or phrase differently; 1% catches real disagreement without
#: flagging cosmetic variance.
DEFAULT_TOLERANCE = 0.01


def question_for(metric: Metric) -> str:
    """Phrase a metric as a natural-language question for the data agent.

    Uses the metric name (what) and definition (how it's measured) — the same
    material a consultant would use to ask. Kept plain and unleading: we're
    testing whether the *built model* can answer, not coaching the agent to a
    number.
    """
    name = metric.name.strip().rstrip("?.")
    definition = (metric.definition or "").strip()
    q = f"What is the {name}"
    if definition and definition.lower() not in name.lower():
        q += f" ({definition.rstrip('.')})"
    # Ask for a bare number. Verified live: without this, data agents answer in
    # verbose markdown (numbered sections, evidence tables) and the value can't
    # be reliably parsed; with it, they return "68". Still non-deterministic —
    # the harness treats a single answer as advisory and can retry.
    return q + "? Respond with only the single numeric value, no words or formatting."


#: Numbers in an NL answer: optional currency, thousands separators, decimals,
#: optional k/m/bn suffix. We take the FIRST such number as the answer — data
#: agents lead with the figure ("Net revenue was £1,240,558.30 for …").
_NUM_RE = re.compile(
    r"[-+]?[\$£€]?\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s?(k|m|bn|billion|million|thousand)?",
    re.I,
)
_SUFFIX = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6,
           "bn": 1e9, "billion": 1e9}


def parse_number(text: str) -> float | None:
    """Extract the leading numeric value from a natural-language answer.

    Handles currency symbols, thousands separators and k/m/bn suffixes. Returns
    None when the answer carries no number — itself a meaningful outcome (the
    agent couldn't answer, e.g. the attribute isn't in the model)."""
    # Data agents answer in markdown with numbered sections ("1. Direct
    # answer", "2. Evidence table"). Strip those ordered-list markers first so
    # the parser doesn't mistake a section number for the metric value — a real
    # failure seen against a live agent.
    text = re.sub(r"(?m)^\s*\d+\.\s+(?=[A-Za-z])", "", text or "")
    m = _NUM_RE.search(text)
    if not m:
        return None
    # Strip currency symbols, commas and the k/m/bn suffix from the match,
    # leaving the digits and decimal point.
    digits = re.sub(r"[^\d.]", "", m.group(0))
    if not re.search(r"\d", digits) or digits.count(".") > 1:
        return None
    value = float(digits)
    suffix = (m.group(2) or "").lower()
    if suffix in _SUFFIX:
        value *= _SUFFIX[suffix]
    return value


@dataclass
class LayerCheck:
    """One layer-scoped question to put to a data agent.

    ``subject`` is the metric or table being checked; ``layer`` says which
    medallion layer it belongs to. The gold path builds these from catalogue
    metrics; bronze/silver checks (row-count fidelity, distinct counts, orphan
    checks) are built from the pipeline's ground truth — see the check builders.
    """

    layer: Layer
    subject: str
    question: str
    golden: float | None = None
    tolerance: float | None = None


@dataclass
class MetricResult:
    """One check's acceptance outcome. (Named for the original gold-metric use;
    now carries any layer-scoped check via ``layer`` + ``subject``.)"""

    metric_id: str
    metric_name: str
    question: str
    answer_text: str
    parsed: float | None
    golden: float | None
    layer: Layer = "gold"
    subject: str = ""
    #: answerable = the agent returned a number. correct = it matches golden.
    answerable: bool = False
    correct: bool | None = None      # None when no golden to compare against
    error: str | None = None
    query: str | None = None

    @property
    def verdict(self) -> str:
        if self.error:
            return "error"
        if not self.answerable:
            return "unanswerable"
        if self.correct is None:
            return "answered"           # answered, but no golden to verify
        return "correct" if self.correct else "wrong"


@dataclass
class AcceptanceReport:
    """The scored result of an acceptance run over a catalogue's metrics."""

    engagement: str = ""
    results: list[MetricResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def answerable(self) -> int:
        return sum(1 for r in self.results if r.answerable)

    @property
    def verified(self) -> int:
        """Answered AND matched a golden — the strong pass."""
        return sum(1 for r in self.results if r.correct is True)

    @property
    def wrong(self) -> int:
        return sum(1 for r in self.results if r.correct is False)

    def summary_line(self) -> str:
        return (f"{self.answerable}/{self.total} answerable · "
                f"{self.verified} verified · {self.wrong} wrong "
                f"vs golden ({self.engagement or 'engagement'})")

    def failures(self) -> list[MetricResult]:
        """Checks that are unanswerable, wrong, or errored — the follow-up list."""
        return [r for r in self.results if r.verdict in ("unanswerable", "wrong", "error")]

    def by_layer(self) -> dict[str, list[MetricResult]]:
        """Results grouped by medallion layer — bronze / silver / gold. The
        layer where results first go wrong localises the failing stage."""
        out: dict[str, list[MetricResult]] = {}
        for r in self.results:
            out.setdefault(r.layer, []).append(r)
        return out

    def first_failing_layer(self) -> str | None:
        """The earliest medallion layer with a wrong/unanswerable check — where
        the pipeline first diverges from ground truth (the diagnosis pointer)."""
        for layer in ("bronze", "silver", "gold"):
            group = self.by_layer().get(layer, [])
            if any(r.verdict in ("wrong", "unanswerable", "error") for r in group):
                return layer
        return None


# ---------------------------------------------------------------- check builders

def metric_checks(catalog: RequirementsCatalog,
                  golden: dict[str, float] | None = None) -> list[LayerCheck]:
    """Gold-layer checks from the catalogue's metrics (the business questions)."""
    golden = golden or {}
    metrics: dict[str, Metric] = {}
    for m in getattr(catalog, "metrics", None) or []:
        metrics.setdefault(m.id, m)
    for f in catalog.facts:
        for m in f.metrics:
            metrics.setdefault(m.id, m)
    checks = []
    for m in metrics.values():
        g = golden.get(m.id, golden.get(m.name))
        checks.append(LayerCheck(layer="gold", subject=m.id,
                                 question=question_for(m), golden=g))
    return checks


def count_checks(layer: Layer, table_counts: dict[str, float]) -> list[LayerCheck]:
    """Row-count fidelity checks for a layer's tables.

    bronze: did we ingest all the source rows? silver/gold: did the transforms
    land the expected counts (dedup, fan-out, conforming)? The ground truth for
    Kingsway lives in KINGSWAY-REGRESSION.md (silver product 60, gold
    f_sales_line 645, …)."""
    return [
        LayerCheck(layer=layer, subject=table,
                   question=(f"How many rows are in the {table} table? "
                             f"Respond with only the single numeric value."),
                   golden=count)
        for table, count in table_counts.items()
    ]


class AcceptanceHarness:
    """Runs metric acceptance against a data agent grounded on the gold layer."""

    def __init__(self, client: DataAgentClient, *, tolerance: float = DEFAULT_TOLERANCE):
        self.client = client
        self.tolerance = tolerance

    def _matches(self, parsed: float, golden: float,
                 tolerance: float | None = None) -> bool:
        tol = self.tolerance if tolerance is None else tolerance
        if golden == 0:
            return abs(parsed) <= tol
        return abs(parsed - golden) / abs(golden) <= tol

    async def check(self, check: LayerCheck) -> MetricResult:
        """Ask one layer-scoped check and score it against its golden."""
        ans = await self.client.ask(check.question)
        if not ans.ok:
            return MetricResult(check.subject, check.subject, check.question, "",
                                None, check.golden, layer=check.layer,
                                subject=check.subject, error=ans.error)
        parsed = parse_number(ans.text)
        answerable = parsed is not None
        correct: bool | None = None
        if answerable and check.golden is not None:
            tol = check.tolerance if check.tolerance is not None else self.tolerance
            correct = self._matches(parsed, check.golden, tol)
        return MetricResult(
            check.subject, check.subject, check.question, ans.text, parsed,
            check.golden, layer=check.layer, subject=check.subject,
            answerable=answerable, correct=correct, query=ans.query)

    async def run_checks(self, checks: list[LayerCheck],
                         engagement: str = "") -> AcceptanceReport:
        """Run any list of layer-scoped checks (bronze / silver / gold) and
        return a report grouped by layer. This is the general entry point —
        build the checks with ``metric_checks`` (gold) and ``count_checks``
        (bronze/silver row-count fidelity)."""
        report = AcceptanceReport(engagement=engagement)
        for c in checks:
            report.results.append(await self.check(c))
        return report

    async def run(self, catalog: RequirementsCatalog,
                  golden: dict[str, float] | None = None) -> AcceptanceReport:
        """Ask every catalogue metric (gold layer) and score against ``golden``.

        Convenience wrapper over ``run_checks`` for the common gold-metric case;
        ``golden`` maps metric id OR name → expected value. For cross-layer
        testing, build checks with ``metric_checks`` + ``count_checks`` and call
        ``run_checks``.
        """
        engagement = ((catalog.frontmatter.engagement.client
                       if catalog.frontmatter and catalog.frontmatter.engagement else "")
                      or "")
        return await self.run_checks(metric_checks(catalog, golden), engagement)
