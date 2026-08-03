from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.build.tools.fabric_provisioning import (
    FabricStackProvisioner,
    ManifestStore,
    StackSpec,
)


def client() -> MagicMock:
    value = MagicMock()
    value.get_workspace_by_name = AsyncMock(return_value=None)
    value.create_workspace = AsyncMock(
        side_effect=lambda name, *_args, **_kwargs: SimpleNamespace(id=f"id-{name}")
    )
    value.assign_workspace_role = AsyncMock()
    value.delete_workspace = AsyncMock()
    value.get_item_by_name = AsyncMock(return_value=None)
    value.upload_item = AsyncMock(
        side_effect=lambda item_dir, item_type, **_kwargs: SimpleNamespace(
            id=f"id-{item_type}-{item_dir.name}"
        )
    )
    return value


@pytest.mark.asyncio
async def test_provision_checkpoints_and_resume_reuses_created_workspaces(tmp_path):
    fabric = client()
    store = ManifestStore(tmp_path / "stack.json")
    spec = StackSpec(
        "agent-e2e-001", "capacity-1", layers=("bronze", "silver"), principals=("spn-1",)
    )
    provisioner = FabricStackProvisioner(fabric)

    first = await provisioner.provision(spec, store)
    second = await provisioner.provision(spec, store)

    assert first.status == second.status == "ready"
    assert fabric.create_workspace.await_count == 2
    assert fabric.assign_workspace_role.await_count == 2
    assert set(second.workspaces) == {"bronze", "silver"}


@pytest.mark.asyncio
async def test_existing_unowned_workspace_stops_before_creating_anything(tmp_path):
    fabric = client()
    fabric.get_workspace_by_name = AsyncMock(
        side_effect=[None, SimpleNamespace(id="somebody-elses")]
    )
    store = ManifestStore(tmp_path / "stack.json")
    provisioner = FabricStackProvisioner(fabric)

    with pytest.raises(ValueError, match="not manifest-owned"):
        await provisioner.provision(
            StackSpec("agent-e2e-002", "capacity-1", layers=("bronze", "silver")),
            store,
        )

    fabric.create_workspace.assert_not_awaited()
    assert store.load().status == "failed"


@pytest.mark.asyncio
async def test_partial_failure_is_durable_and_resume_finishes(tmp_path):
    fabric = client()
    fabric.create_workspace = AsyncMock(
        side_effect=[SimpleNamespace(id="bronze-id"), TimeoutError("transient")]
    )
    store = ManifestStore(tmp_path / "stack.json")
    provisioner = FabricStackProvisioner(fabric)
    spec = StackSpec("agent-e2e-003", "capacity-1", layers=("bronze", "silver"))

    with pytest.raises(TimeoutError):
        await provisioner.provision(spec, store)
    assert set(store.load().workspaces) == {"bronze"}

    fabric.create_workspace = AsyncMock(return_value=SimpleNamespace(id="silver-id"))
    resumed = await provisioner.provision(spec, store)
    assert resumed.status == "ready"
    assert resumed.workspaces["bronze"].workspace_id == "bronze-id"


@pytest.mark.asyncio
async def test_teardown_requires_exact_confirmation_and_deletes_only_owned(tmp_path):
    fabric = client()
    store = ManifestStore(tmp_path / "stack.json")
    provisioner = FabricStackProvisioner(fabric)
    await provisioner.provision(
        StackSpec("agent-e2e-004", "capacity-1", layers=("bronze", "silver")), store
    )

    with pytest.raises(ValueError, match="confirmation"):
        await provisioner.teardown(store, confirmation="yes")
    fabric.delete_workspace.assert_not_awaited()

    deleted = await provisioner.teardown(store, confirmation="delete:agent-e2e-004")
    assert deleted.status == "deleted"
    assert fabric.delete_workspace.await_count == 2

    await provisioner.teardown(store, confirmation="delete:agent-e2e-004")
    assert fabric.delete_workspace.await_count == 2


@pytest.mark.asyncio
async def test_recovery_requires_confirmation_and_exact_capacity(tmp_path):
    fabric = client()
    fabric.get_workspace_by_name = AsyncMock(
        side_effect=[
            SimpleNamespace(id="bronze-id", capacity_id="capacity-1"),
            SimpleNamespace(id="silver-id", capacity_id="capacity-1"),
        ]
    )
    store = ManifestStore(tmp_path / "stack.json")
    spec = StackSpec("agent-e2e-005", "capacity-1", layers=("bronze", "silver"))
    # Seed the checkpoint that exists before create calls begin.
    from data_platform_agents.build.tools.fabric_provisioning import StackManifest

    store.save(
        StackManifest(
            stack_id=spec.stack_id,
            capacity_id=spec.capacity_id,
            created_at="2026-08-03T00:00:00+00:00",
        )
    )
    provisioner = FabricStackProvisioner(fabric)

    with pytest.raises(ValueError, match="confirmation"):
        await provisioner.recover_created_stack(spec, store, confirmation="yes")
    recovered = await provisioner.recover_created_stack(
        spec, store, confirmation="recover:agent-e2e-005"
    )

    assert recovered.status == "ready"
    assert {record.workspace_id for record in recovered.workspaces.values()} == {
        "bronze-id",
        "silver-id",
    }


@pytest.mark.asyncio
async def test_item_bootstrap_checkpoints_partial_failure_and_resumes(tmp_path):
    fabric = client()
    store = ManifestStore(tmp_path / "stack.json")
    provisioner = FabricStackProvisioner(fabric)
    await provisioner.provision(
        StackSpec("agent-e2e-006", "capacity-1", layers=("silver",)), store
    )
    root = tmp_path / "silver"
    (root / "lake.Lakehouse").mkdir(parents=True)
    (root / "orchestrator.Notebook").mkdir()
    fabric.upload_item = AsyncMock(
        side_effect=[SimpleNamespace(id="lake-id"), TimeoutError("transient")]
    )

    with pytest.raises(TimeoutError):
        await provisioner.bootstrap_items(store, {"silver": root})
    checkpoint = store.load().workspaces["silver"]
    assert set(checkpoint.items) == {"Lakehouse:lake"}

    fabric.upload_item = AsyncMock(return_value=SimpleNamespace(id="notebook-id"))
    resumed = await provisioner.bootstrap_items(store, {"silver": root})
    assert set(resumed.workspaces["silver"].items) == {
        "Lakehouse:lake",
        "Notebook:orchestrator",
    }
    fabric.upload_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_item_bootstrap_refuses_unowned_collision(tmp_path):
    fabric = client()
    store = ManifestStore(tmp_path / "stack.json")
    provisioner = FabricStackProvisioner(fabric)
    await provisioner.provision(
        StackSpec("agent-e2e-007", "capacity-1", layers=("gold",)), store
    )
    root = tmp_path / "gold"
    (root / "gold.Lakehouse").mkdir(parents=True)
    fabric.get_item_by_name.return_value = SimpleNamespace(id="unowned")

    with pytest.raises(ValueError, match="not manifest-owned"):
        await provisioner.bootstrap_items(store, {"gold": root})
    fabric.upload_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_item_recovery_requires_confirmation_and_checkpoints_exact_match(tmp_path):
    fabric = client()
    store = ManifestStore(tmp_path / "stack.json")
    provisioner = FabricStackProvisioner(fabric)
    await provisioner.provision(
        StackSpec("agent-e2e-008", "capacity-1", layers=("bronze",)), store
    )
    root = tmp_path / "bronze"
    (root / "bronze-env.Environment").mkdir(parents=True)
    fabric.get_item_by_name.return_value = SimpleNamespace(id="environment-id")

    with pytest.raises(ValueError, match="confirmation"):
        await provisioner.recover_created_items(
            store, {"bronze": root}, confirmation="yes"
        )
    recovered = await provisioner.recover_created_items(
        store,
        {"bronze": root},
        confirmation="recover-items:agent-e2e-008",
    )

    assert recovered.workspaces["bronze"].items[
        "Environment:bronze-env"
    ].item_id == "environment-id"
