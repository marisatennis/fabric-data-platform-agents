"""Data-agent diagnosis — hypotheses for a failing build (#59011/DA3, B5).

Exercised with a FAKE client (no live Fabric). What these pin down: a build
failure symptom becomes targeted, answer-shaped questions; the agent's answers
come back as advisory hypotheses; a blank/failed answer is a non-event, not a
crash; and the DebugEngineer prompt gains a Data Investigation section only when
hypotheses are present.
"""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext
from data_platform_agents.evals.data_agent import (
    DataAgentAnswer,
    DataAgentDiagnoser,
    Symptom,
    questions_for,
    render_hypotheses,
)
from data_platform_agents.build.agents.debug_engineer import DebugEngineer


class FakeClient:
    def __init__(self, reply="KW-0817 appears 3 times; KW-0823 twice.",
                 ok=True, empty=False):
        self.reply, self.ok, self.empty = reply, ok, empty
        self.asked: list[str] = []

    async def ask(self, question: str) -> DataAgentAnswer:
        self.asked.append(question)
        if not self.ok:
            return DataAgentAnswer(error="TimeoutError")
        return DataAgentAnswer(text="" if self.empty else self.reply, query="SELECT ...")


class TestQuestionsFor:
    def test_row_fanout_asks_which_keys_duplicate(self):
        qs = questions_for(Symptom(kind="row_fanout", table="f_sales_line",
                                   detail="754 rows, expected 645", columns=["sku"]))
        assert any("appear more than once" in q for q in qs)
        assert all("f_sales_line" in q for q in qs)
        assert any("sku" in q for q in qs)

    def test_orphan_fks_names_the_dimension(self):
        qs = questions_for(Symptom(kind="orphan_fks", table="f_sales_line",
                                   columns=["FK_StoreID"], related_table="d_store"))
        assert any("d_store" in q and "no matching row" in q for q in qs)

    def test_dq_failed_includes_the_detail(self):
        qs = questions_for(Symptom(kind="dq_failed", table="d_customer",
                                   detail="120 rows but 121 expected (missing UNKNOWN)"))
        assert any("missing UNKNOWN" in q for q in qs)


class TestDiagnoser:
    @pytest.mark.asyncio
    async def test_returns_hypotheses_from_the_agent(self):
        d = DataAgentDiagnoser(FakeClient())
        hyps = await d.diagnose(Symptom(kind="row_fanout", table="f_sales_line",
                                        columns=["sku"]))
        assert hyps and "KW-0817" in hyps[0].finding
        assert hyps[0].query == "SELECT ..."

    @pytest.mark.asyncio
    async def test_blank_answer_yields_no_hypothesis_not_a_crash(self):
        d = DataAgentDiagnoser(FakeClient(empty=True))
        assert await d.diagnose(Symptom(kind="row_fanout", table="t")) == []

    @pytest.mark.asyncio
    async def test_client_error_is_swallowed(self):
        d = DataAgentDiagnoser(FakeClient(ok=False))
        assert await d.diagnose(Symptom(kind="generic", table="t", detail="x")) == []


class TestRenderAndPrompt:
    @pytest.mark.asyncio
    async def test_render_is_empty_when_no_hypotheses(self):
        assert render_hypotheses([]) == ""

    @pytest.mark.asyncio
    async def test_render_includes_question_answer_and_query(self):
        d = DataAgentDiagnoser(FakeClient())
        text = render_hypotheses(await d.diagnose(
            Symptom(kind="row_fanout", table="f_sales_line", columns=["sku"])))
        assert "Q:" in text and "A:" in text and "KW-0817" in text and "query:" in text

    def test_debug_prompt_shows_data_investigation_only_when_present(self, ):
        eng = DebugEngineer.__new__(DebugEngineer)  # no runtime needed for prompt build
        ctx_with = AgentContext(workflow_id="w", artifacts={
            "error_message": "boom",
            "data_agent_hypotheses": "- Q: which skus dup? \n  A: KW-0817 x3"})
        ctx_without = AgentContext(workflow_id="w", artifacts={"error_message": "boom"})
        with_prompt = eng._build_debug_prompt("t", ctx_with)
        without_prompt = eng._build_debug_prompt("t", ctx_without)
        assert "Data Investigation" in with_prompt and "KW-0817" in with_prompt
        assert "Data Investigation" not in without_prompt
