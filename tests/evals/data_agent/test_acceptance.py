"""The non-deterministic testing layer — acceptance harness (#59008/DA2).

The harness is exercised with a FAKE data-agent client (canned answers), so
these tests make zero live calls and need neither the mcp SDK nor Fabric. What
they pin down is the layer's judgement: it asks the client's own questions and
scores the answers against golden values — the test that catches what the
deterministic gates can't (B6 unsliceable dims, B7 wrong totals).
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.schemas.catalog import (
    CatalogFrontmatter,
    EngagementMeta,
    Fact,
    Metric,
    Owner,
    RequirementsCatalog,
)
from data_platform_agents.evals.data_agent import (
    AcceptanceHarness,
    DataAgentAnswer,
    mcp_url,
    parse_number,
    question_for,
)

O = Owner(name="Sam", role="Data Owner", email="sam@example.co")


class FakeClient:
    """A data agent that answers from a scripted {question-substring: answer}."""

    def __init__(self, answers: dict[str, str] | None = None,
                 error: str | None = None):
        self.answers = answers or {}
        self.error = error
        self.asked: list[str] = []

    async def ask(self, question: str) -> DataAgentAnswer:
        self.asked.append(question)
        if self.error:
            return DataAgentAnswer(error=self.error)
        for key, text in self.answers.items():
            if key.lower() in question.lower():
                return DataAgentAnswer(text=text)
        return DataAgentAnswer(text="I don't have that information.")


def _metric(mid, name, definition=""):
    return Metric(id=mid, name=name,
                  definition=definition or f"the {name.lower()}", metric_owner=O)


def _catalog(metrics, nested=True):
    fm = CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="Kingsway Retail", project="Trading Pack",
                                  start_date=date(2026, 6, 1)),
        phase="design_refinement")
    fact = Fact(name="f_sales_line", grain="one row per order line",
                owner=O, metrics=list(metrics))
    return RequirementsCatalog(frontmatter=fm, facts=[fact])


# --------------------------------------------------------------- number parsing

class TestParseNumber:
    @pytest.mark.parametrize("text,expected", [
        ("Net revenue was £1,240,558.30 for the pack.", 1240558.30),
        ("The total is 645.", 645.0),
        ("Approximately 1.2m units.", 1_200_000.0),
        ("About 33k customers.", 33_000.0),
        ("$2,500 in fees.", 2500.0),
        ("2.4 billion", 2_400_000_000.0),
    ])
    def test_extracts_the_leading_figure(self, text, expected):
        assert parse_number(text) == expected

    def test_no_number_returns_none(self):
        assert parse_number("I can't answer that from the available data.") is None
        assert parse_number("") is None


# ------------------------------------------------------------ question phrasing

class TestQuestionFor:
    def test_uses_name_and_definition(self):
        q = question_for(_metric("M-001", "Net revenue", "gross takings excluding VAT"))
        assert "Net revenue" in q
        assert "excluding VAT" in q
        assert "only the single numeric value" in q

    def test_omits_definition_when_redundant(self):
        q = question_for(_metric("M-001", "Stock on hand", "stock on hand"))
        assert q.startswith("What is the Stock on hand?")


# --------------------------------------------------------------------- harness

class TestAcceptanceHarness:
    @pytest.mark.asyncio
    async def test_correct_answer_is_verified_against_golden(self):
        client = FakeClient({"net revenue": "Net revenue was £1,240,558.30."})
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, {"M-001": 1240558.30})
        r = report.results[0]
        assert r.verdict == "correct"
        assert report.verified == 1 and report.wrong == 0

    @pytest.mark.asyncio
    async def test_wrong_answer_is_caught_against_golden(self):
        # B7 in miniature: guest rows dropped → the total the agent reports is
        # short of the golden, and the harness flags it.
        client = FakeClient({"net revenue": "Net revenue was £900,000."})
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, {"M-001": 1240558.30})
        assert report.results[0].verdict == "wrong"
        assert report.wrong == 1
        assert report.results[0] in report.failures()

    @pytest.mark.asyncio
    async def test_unanswerable_metric_is_flagged(self):
        # B6 in miniature: the attribute isn't in the model, so the agent can't
        # answer — no number comes back.
        client = FakeClient({"net revenue": "I don't have a field for that."})
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, {"M-001": 1240558.30})
        r = report.results[0]
        assert r.verdict == "unanswerable"
        assert r.answerable is False
        assert report.answerable == 0

    @pytest.mark.asyncio
    async def test_answered_without_golden_is_not_scored_wrong(self):
        client = FakeClient({"net revenue": "£1,240,558.30"})
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, golden=None)
        r = report.results[0]
        assert r.verdict == "answered"      # answerable, but nothing to verify against
        assert r.correct is None

    @pytest.mark.asyncio
    async def test_tolerance_allows_rounding(self):
        client = FakeClient({"units": "About 2,772 units on hand."})
        cat = _catalog([_metric("M-001", "Stock units")])
        # golden 2775 vs 2772 = 0.1% < 1% default tolerance → correct
        report = await AcceptanceHarness(client).run(cat, {"M-001": 2775})
        assert report.results[0].verdict == "correct"

    @pytest.mark.asyncio
    async def test_client_error_becomes_an_error_verdict_not_a_crash(self):
        client = FakeClient(error="TimeoutError: agent unreachable")
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, {"M-001": 1.0})
        r = report.results[0]
        assert r.verdict == "error"
        assert "Timeout" in r.error

    @pytest.mark.asyncio
    async def test_golden_can_key_on_metric_name(self):
        client = FakeClient({"net revenue": "£100"})
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, {"Net revenue": 100.0})
        assert report.results[0].verdict == "correct"

    @pytest.mark.asyncio
    async def test_every_metric_is_asked_its_own_question(self):
        client = FakeClient({"net revenue": "£100", "stock on hand": "50"})
        cat = _catalog([_metric("M-001", "Net revenue"),
                        _metric("M-002", "Stock on hand")])
        report = await AcceptanceHarness(client).run(cat, {"M-001": 100.0, "M-002": 50.0})
        assert report.total == 2
        assert report.verified == 2
        assert len(client.asked) == 2

    @pytest.mark.asyncio
    async def test_summary_line_reports_the_score(self):
        client = FakeClient({"revenue": "10", "margin": "999"})
        cat = _catalog([_metric("M-001", "revenue"), _metric("M-002", "margin"),
                        _metric("M-003", "footfall")])
        report = await AcceptanceHarness(client).run(
            cat, {"M-001": 10.0, "M-002": 20.0})  # M-002 wrong, M-003 unanswerable+no golden
        assert report.total == 3
        assert report.answerable == 2         # a, b answered; c not
        assert report.verified == 1           # only a matches
        assert "1 verified" in report.summary_line()


class TestMcpUrl:
    def test_builds_the_published_agent_endpoint(self):
        url = mcp_url("ws-123", "da-456")
        assert url == ("https://api.fabric.microsoft.com/v1/mcp/workspaces/ws-123"
                       "/dataagents/da-456/agent")


class TestLayerScopedChecks:
    """The data agent tests every medallion layer, not just gold — and the
    layer where results first go wrong localises the failing pipeline stage."""

    @pytest.mark.asyncio
    async def test_count_checks_run_at_bronze_and_silver(self):
        from data_platform_agents.evals.data_agent import count_checks
        client = FakeClient({"pos_order_line table": "645",
                             "product table": "60"})
        checks = (count_checks("bronze", {"pos_order_line": 645})
                  + count_checks("silver", {"product": 60}))
        report = await AcceptanceHarness(client).run_checks(checks, engagement="Kingsway")
        assert report.verified == 2
        layers = report.by_layer()
        assert set(layers) == {"bronze", "silver"}
        assert layers["bronze"][0].subject == "pos_order_line"

    @pytest.mark.asyncio
    async def test_first_failing_layer_localises_the_break(self):
        # silver product count is wrong (dedup didn't drop the planted dup SKUs,
        # B3/D7), gold inherits it — the harness points at SILVER, not gold.
        from data_platform_agents.evals.data_agent import count_checks
        client = FakeClient({"product table": "63",          # should be 60
                             "f_sales_line table": "754"})    # should be 645
        checks = (count_checks("silver", {"product": 60})
                  + count_checks("gold", {"f_sales_line": 645}))
        report = await AcceptanceHarness(client).run_checks(checks)
        assert report.wrong == 2
        assert report.first_failing_layer() == "silver"

    @pytest.mark.asyncio
    async def test_clean_pipeline_has_no_failing_layer(self):
        from data_platform_agents.evals.data_agent import count_checks
        client = FakeClient({"product table": "60", "f_sales_line table": "645"})
        checks = (count_checks("silver", {"product": 60})
                  + count_checks("gold", {"f_sales_line": 645}))
        report = await AcceptanceHarness(client).run_checks(checks)
        assert report.first_failing_layer() is None
        assert report.verified == 2

    @pytest.mark.asyncio
    async def test_gold_metric_checks_are_layer_tagged(self):
        client = FakeClient({"net revenue": "100"})
        cat = _catalog([_metric("M-001", "Net revenue")])
        report = await AcceptanceHarness(client).run(cat, {"M-001": 100.0})
        assert report.results[0].layer == "gold"
