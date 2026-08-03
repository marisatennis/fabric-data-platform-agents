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
