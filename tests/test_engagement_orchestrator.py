from __future__ import annotations

from collections import defaultdict

import pytest

from data_platform_agents.core.base_agent import AgentResult, AgentStatus
from data_platform_agents.engagement import (
    EngagementOrchestrator,
    GateStatus,
    GateVerdict,
    JsonRunStore,
    RunStatus,
    StepSpec,
    modelling_metric_gate,
)
from data_platform_agents.modelling.agents.modeller import Modeller


def completed(name: str, output=None, **artifacts) -> AgentResult:
    return AgentResult(
        agent_name=name,
        status=AgentStatus.COMPLETED,
        output=output,
        artifacts=artifacts,
    )


def failed(name: str, error: str) -> AgentResult:
    return AgentResult(agent_name=name, status=AgentStatus.FAILED, error=error)


@pytest.mark.asyncio
async def test_partial_failure_resumes_without_reexecuting_ok_steps(tmp_path):
    calls = defaultdict(int)

    async def discovery(_):
        calls["discovery"] += 1
        return completed("discovery", {"catalogue": "v1"}, catalogue={"metrics": []})

    async def modelling(_):
        calls["modelling"] += 1
        if calls["modelling"] == 1:
            return failed("modelling", "ValueError: invalid logical model")
        return completed("modelling", "model-v1")

    store = JsonRunStore(tmp_path)
    workflow = EngagementOrchestrator(
        store=store,
        require_approval=False,
        steps=[StepSpec("discovery", runner=discovery), StepSpec("modelling", runner=modelling)],
    )

    first = await workflow.run("resume-me")
    assert first.status is RunStatus.FAILED
    second = await workflow.run("resume-me")

    assert second.status is RunStatus.COMPLETED
    assert calls == {"discovery": 1, "modelling": 2}
    assert second.steps["discovery"].output == {"catalogue": "v1"}


def test_modelling_gate_rejects_one_unmapped_catalogue_metric():
    catalogue = {
        "metrics": [{"id": "M-001"}, {"id": "M-002"}],
        "facts": [{"name": "f_sales", "metrics": [{"id": "M-001"}]}],
    }

    verdict = modelling_metric_gate({"augmented_catalogue": catalogue})

    assert verdict.status is GateStatus.FAILED
    assert verdict.reasons == ("catalogue metrics not mapped to a fact: M-002",)


@pytest.mark.asyncio
async def test_transient_failure_retries_but_fatal_failure_stops(tmp_path):
    transient_calls = 0
    fatal_calls = 0

    async def transient(_):
        nonlocal transient_calls
        transient_calls += 1
        if transient_calls == 1:
            return failed("transient", "HTTP status 503: service unavailable")
        return completed("transient")

    async def fatal(_):
        nonlocal fatal_calls
        fatal_calls += 1
        return failed("fatal", "AnalysisException: unresolved_column customer_id")

    workflow = EngagementOrchestrator(
        store=JsonRunStore(tmp_path),
        require_approval=False,
        steps=[StepSpec("transient", runner=transient), StepSpec("fatal", runner=fatal)],
    )
    state = await workflow.run("classified")

    assert state.status is RunStatus.FAILED
    assert transient_calls == 2
    assert fatal_calls == 1
    assert state.steps["transient"].attempts == 2
    assert state.steps["fatal"].failure_classification["category"] == "non_retryable"


@pytest.mark.asyncio
async def test_hitl_pauses_then_resumes_only_after_persisted_approval(tmp_path):
    modelling_calls = 0

    async def modelling(_):
        nonlocal modelling_calls
        modelling_calls += 1
        return completed("modelling")

    store = JsonRunStore(tmp_path)
    workflow = EngagementOrchestrator(
        store=store,
        steps=[
            StepSpec("discovery", runner=lambda _: completed("discovery")),
            StepSpec(
                EngagementOrchestrator.APPROVAL_STEP,
                gate=lambda _: GateVerdict.needs_human("placeholder"),
            ),
            StepSpec("modelling", runner=modelling),
        ],
    )

    paused = await workflow.run("hitl")
    assert paused.status is RunStatus.PAUSED
    approval = paused.steps[EngagementOrchestrator.APPROVAL_STEP]
    assert approval.verdict.status is GateStatus.NEEDS_HUMAN
    assert modelling_calls == 0

    store.approve("hitl", actor="reviewer@example.com")
    resumed = await workflow.run("hitl")
    assert resumed.status is RunStatus.COMPLETED
    assert modelling_calls == 1
    assert resumed.approvals[0]["actor"] == "reviewer@example.com"


@pytest.mark.asyncio
async def test_modeller_returns_augmented_catalogue_artifact():
    source = {"metrics": [{"id": "M-001"}]}
    augmented = {**source, "facts": [{"name": "f_sales", "metrics": source["metrics"]}]}

    result = await Modeller(core=lambda _: augmented).execute(source)

    assert result.success
    assert result.output is augmented
    assert result.artifacts["augmented_catalogue"] is augmented


@pytest.mark.asyncio
async def test_single_table_chain_composes_offline_with_agent_results(tmp_path):
    catalogue = {
        "metrics": [{"id": "M-001"}],
        "facts": [{"name": "f_sales", "metrics": [{"id": "M-001"}]}],
    }
    seen = {}

    async def build(context):
        seen.update(context)
        return completed("build", "f_sales")

    workflow = EngagementOrchestrator.for_single_table(
        store=JsonRunStore(tmp_path),
        require_approval=False,
        discovery=lambda _: completed("discovery", artifacts="catalogue"),
        modelling=lambda _: completed("modelling", catalogue, augmented_catalogue=catalogue),
        build_table=build,
    )

    state = await workflow.run("offline-chain")

    assert state.status is RunStatus.COMPLETED
    assert seen["augmented_catalogue"] == catalogue
    assert state.steps["gate:modelling"].verdict.status is GateStatus.OK
