"""Microsoft Agent Framework governed context-provider tests (#60438)."""

import hashlib

import pytest
from agent_framework import Message, SessionContext
from pydantic import ValidationError

from data_platform_agents.engagement import (
    Authority,
    ContextBudget,
    GovernedContextItem,
    GovernedContextProvider,
    KnowledgeKind,
    KnowledgeRef,
    MandatoryContextBundle,
    MandatoryContextKind,
    MandatoryContextReceipt,
    SnapshotContextResolver,
)


def _hash(value):
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def _ref(kind, authority, stable_id, version="1", engagement="meridian"):
    return KnowledgeRef(
        authority=authority,
        kind=kind,
        stable_id=stable_id,
        version_id=version,
        content_hash=_hash(f"{stable_id}:{version}"),
        source_uri=f"urn:{authority.value}:{stable_id}:{version}",
        engagement_id=engagement,
    )


def _bundle(**content_overrides):
    content = {
        MandatoryContextKind.ENGAGEMENT: "Engagement meridian, run run-1.",
        MandatoryContextKind.ARTIFACT: "Approved MappingSpec package v7.",
        MandatoryContextKind.DECISION: "Decision D-4 approved daily grain.",
        MandatoryContextKind.ENGINE: "DeltaGen capability manifest 2026.08.",
    }
    content.update(content_overrides)
    refs = {
        MandatoryContextKind.ENGAGEMENT: _ref(
            KnowledgeKind.WORKFLOW_STATE, Authority.WORKFLOW_STORE, "run-1"
        ),
        MandatoryContextKind.ARTIFACT: _ref(
            KnowledgeKind.ARTIFACT, Authority.ENGAGEMENT_ARTIFACT_STORE, "mapping-v7", "7"
        ),
        MandatoryContextKind.DECISION: _ref(
            KnowledgeKind.ARTIFACT, Authority.ENGAGEMENT_ARTIFACT_STORE, "decision-d4", "4"
        ),
        MandatoryContextKind.ENGINE: _ref(
            KnowledgeKind.CODE, Authority.GIT, "engine-capabilities", "abc123"
        ),
    }
    return MandatoryContextBundle(
        engagement_id="meridian",
        run_id="run-1",
        node_id="create_mappings",
        items=tuple(
            GovernedContextItem(kind=kind, content=value, source=refs[kind])
            for kind, value in reversed(tuple(content.items()))
        ),
    )


def _framework_context(**metadata):
    values = {
        "engagement_id": "meridian",
        "run_id": "run-1",
        "node_id": "create_mappings",
    }
    values.update(metadata)
    return SessionContext(
        input_messages=[Message(role="user", contents=["Build mappings"])], metadata=values
    )


@pytest.mark.asyncio
async def test_provider_injects_all_mandatory_context_deterministically():
    provider = GovernedContextProvider(SnapshotContextResolver((_bundle(),)))
    context = _framework_context()
    state = {}
    await provider.before_run(agent=None, session=None, context=context, state=state)

    messages = context.context_messages[provider.source_id]
    assert [message.additional_properties["context_kind"] for message in messages] == [
        "artifact",
        "decision",
        "engagement",
        "engine",
    ]
    assert all("source_hash" in message.additional_properties for message in messages)
    assert all("source_version" in message.additional_properties for message in messages)
    assert all(message.role == "user" for message in messages)
    assert "cannot override" in context.instructions[0]

    receipt = MandatoryContextReceipt.model_validate_json(state["last_injection"])
    assert receipt.node_id == "create_mappings"
    assert len(receipt.items) == 4
    assert context.metadata["mandatory_context_receipt_hash"].startswith("sha256:")


@pytest.mark.asyncio
async def test_same_bundle_produces_same_order_and_receipt_hash():
    provider = GovernedContextProvider(SnapshotContextResolver((_bundle(),)))
    hashes = []
    for _ in range(2):
        context = _framework_context()
        await provider.before_run(agent=None, session=None, context=context, state={})
        hashes.append(context.metadata["mandatory_context_receipt_hash"])
    assert hashes[0] == hashes[1]


@pytest.mark.asyncio
async def test_per_kind_and_total_budgets_fail_closed_without_truncation():
    provider = GovernedContextProvider(
        SnapshotContextResolver((_bundle(artifact="123456"),)),
        budget=ContextBudget(
            total_chars=1000,
            engagement_chars=50,
            artifact_chars=5,
            decision_chars=50,
            engine_chars=50,
        ),
    )
    context = _framework_context()
    state = {}
    with pytest.raises(RuntimeError, match="artifact context exceeds"):
        await provider.before_run(agent=None, session=None, context=context, state=state)
    assert context.context_messages == {}
    assert state == {}

    provider = GovernedContextProvider(
        SnapshotContextResolver((_bundle(),)),
        budget=ContextBudget(
            total_chars=10,
            engagement_chars=100,
            artifact_chars=100,
            decision_chars=100,
            engine_chars=100,
        ),
    )
    with pytest.raises(RuntimeError, match="total context budget"):
        await provider.before_run(
            agent=None, session=None, context=_framework_context(), state={}
        )


@pytest.mark.asyncio
async def test_framework_scope_metadata_is_mandatory():
    provider = GovernedContextProvider(SnapshotContextResolver((_bundle(),)))
    context = _framework_context()
    del context.metadata["node_id"]
    with pytest.raises(ValueError, match="requires node_id"):
        await provider.before_run(agent=None, session=None, context=context, state={})


def test_bundle_requires_all_four_kinds_and_one_engagement():
    bundle = _bundle()
    with pytest.raises(ValidationError, match="requires engagement"):
        MandatoryContextBundle(
            engagement_id="meridian",
            run_id="run-1",
            node_id="node",
            items=(bundle.items[0],) * 4,
        )
    foreign = bundle.items[0].model_copy(
        update={"source": bundle.items[0].source.model_copy(update={"engagement_id": "other"})}
    )
    with pytest.raises(ValidationError, match="cannot cross engagement"):
        MandatoryContextBundle(
            engagement_id="meridian",
            run_id="run-1",
            node_id="node",
            items=(foreign, *bundle.items[1:]),
        )


def test_snapshot_resolver_rejects_missing_and_duplicate_scopes():
    bundle = _bundle()
    with pytest.raises(ValueError, match="duplicate"):
        SnapshotContextResolver((bundle, bundle))
    resolver = SnapshotContextResolver((bundle,))
    with pytest.raises(LookupError, match="not available"):
        resolver.resolve(engagement_id="meridian", run_id="run-1", node_id="other")
