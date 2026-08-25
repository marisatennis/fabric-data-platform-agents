"""Non-deterministic testing layer — Fabric data agents (#59008).

An extra layer on top of the deterministic gates: a published Fabric data agent
grounded on the gold layer answers the business's questions in natural language,
and the harness scores those answers against golden values. Catches what gates
can't — whether the requirement the client stated can actually be answered from
what was built.
"""

from .acceptance import (
    AcceptanceHarness,
    AcceptanceReport,
    Layer,
    LayerCheck,
    MetricResult,
    count_checks,
    metric_checks,
    parse_number,
    question_for,
)
from .client import (
    DataAgentAnswer,
    DataAgentClient,
    FabricDataAgentClient,
    mcp_url,
)
from .diagnosis import (
    DataAgentDiagnoser,
    Hypothesis,
    Symptom,
    questions_for,
    render_hypotheses,
)

__all__ = [
    "DataAgentAnswer",
    "DataAgentClient",
    "FabricDataAgentClient",
    "mcp_url",
    "AcceptanceHarness",
    "AcceptanceReport",
    "Layer",
    "LayerCheck",
    "MetricResult",
    "count_checks",
    "metric_checks",
    "parse_number",
    "question_for",
    "DataAgentDiagnoser",
    "Symptom",
    "Hypothesis",
    "questions_for",
    "render_hypotheses",
]
