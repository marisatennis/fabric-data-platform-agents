"""Manifest-driven provisioning and guarded teardown of Fabric workspace stacks."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

MANIFEST_VERSION = 1
DEFAULT_LAYERS = ("bronze", "silver", "gold", "log", "reporting")
_STACK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")


class FabricWorkspaceClient(Protocol):
    async def get_workspace_by_name(self, name: str): ...

    async def create_workspace(self, name: str, capacity_id: str, description: str = ""): ...

    async def assign_workspace_role(
        self, workspace_id: str, principal_id: str, role: str = "Member"
    ) -> None: ...

    async def delete_workspace(self, workspace_id: str) -> None: ...

    async def get_item_by_name(
        self, name: str, item_type: str, workspace_id: str | None = None
    ): ...

    async def upload_item(
        self, item_dir: Path, item_type: str, workspace_id: str | None = None
    ): ...


@dataclass(frozen=True)
class StackSpec:
    stack_id: str
    capacity_id: str
    layers: tuple[str, ...] = DEFAULT_LAYERS
    principals: tuple[str, ...] = ()
    principal_role: str = "Member"

    def __post_init__(self) -> None:
        if not _STACK_ID.fullmatch(self.stack_id):
            raise ValueError("stack_id must be 3-40 lowercase letters, digits, or hyphens")
        if not self.capacity_id.strip():
            raise ValueError("capacity_id is required")
        if not self.layers or len(self.layers) != len(set(self.layers)):
            raise ValueError("layers must be non-empty and unique")
        if any(not _STACK_ID.fullmatch(layer) for layer in self.layers):
            raise ValueError("layer names must use lowercase letters, digits, or hyphens")
        if self.principal_role not in {"Admin", "Member", "Contributor", "Viewer"}:
            raise ValueError("unsupported workspace role")


@dataclass
class ItemRecord:
    name: str
    item_type: str
    item_id: str
    source_path: str
    created: bool = True


@dataclass
class WorkspaceRecord:
    layer: str
    name: str
    workspace_id: str
    created: bool
    roles_assigned: list[str] = field(default_factory=list)
    items: dict[str, ItemRecord] = field(default_factory=dict)
    deleted_at: str | None = None


@dataclass
class StackManifest:
    stack_id: str
    capacity_id: str
    created_at: str
    status: str = "provisioning"
    manifest_version: int = MANIFEST_VERSION
    workspaces: dict[str, WorkspaceRecord] = field(default_factory=dict)
    error: str | None = None


class ManifestStore:
    """Atomic JSON persistence so a crashed provision can be resumed or torn down."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> StackManifest | None:
        if not self.path.exists():
            return None
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if raw.get("manifest_version") != MANIFEST_VERSION:
            raise ValueError(f"unsupported stack manifest version: {raw.get('manifest_version')}")
        workspaces = {}
        for layer, record in raw.get("workspaces", {}).items():
            record["items"] = {
                key: ItemRecord(**item) for key, item in record.get("items", {}).items()
            }
            workspaces[layer] = WorkspaceRecord(**record)
        raw["workspaces"] = workspaces
        return StackManifest(**raw)

    def save(self, manifest: StackManifest) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(asdict(manifest), handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


class FabricStackProvisioner:
    """Create isolated workspace sets and delete only manifest-owned resources."""

    def __init__(self, client: FabricWorkspaceClient):
        self.client = client

    async def provision(self, spec: StackSpec, store: ManifestStore) -> StackManifest:
        manifest = store.load()
        if manifest is None:
            manifest = StackManifest(
                stack_id=spec.stack_id,
                capacity_id=spec.capacity_id,
                created_at=datetime.now(UTC).isoformat(),
            )
            store.save(manifest)
        elif manifest.stack_id != spec.stack_id or manifest.capacity_id != spec.capacity_id:
            raise ValueError("manifest belongs to a different stack or capacity")
        elif manifest.status == "ready":
            return manifest

        names = {layer: f"{spec.stack_id}-{layer}" for layer in spec.layers}
        # Preflight prevents us from accidentally adopting or deleting a stack
        # that somebody created outside this manifest.
        for layer, name in names.items():
            if layer in manifest.workspaces:
                continue
            existing = await self.client.get_workspace_by_name(name)
            if existing is not None:
                manifest.status = "failed"
                manifest.error = f"workspace already exists but is not manifest-owned: {name}"
                store.save(manifest)
                raise ValueError(manifest.error)

        try:
            for layer, name in names.items():
                record = manifest.workspaces.get(layer)
                if record is None:
                    workspace = await self.client.create_workspace(
                        name,
                        spec.capacity_id,
                        description=(
                            f"Ephemeral data-platform agent stack {spec.stack_id}; "
                            "delete only via its manifest"
                        ),
                    )
                    record = WorkspaceRecord(
                        layer=layer,
                        name=name,
                        workspace_id=workspace.id,
                        created=True,
                    )
                    manifest.workspaces[layer] = record
                    store.save(manifest)
                for principal_id in spec.principals:
                    if principal_id in record.roles_assigned:
                        continue
                    await self.client.assign_workspace_role(
                        record.workspace_id, principal_id, spec.principal_role
                    )
                    record.roles_assigned.append(principal_id)
                    store.save(manifest)
        except (ConnectionError, TimeoutError, RuntimeError, ValueError) as exc:
            manifest.status = "failed"
            manifest.error = f"{type(exc).__name__}: {exc}"
            store.save(manifest)
            raise

        manifest.status = "ready"
        manifest.error = None
        store.save(manifest)
        return manifest

    async def recover_created_stack(
        self, spec: StackSpec, store: ManifestStore, *, confirmation: str
    ) -> StackManifest:
        """Recover create calls that completed after the client lost its response.

        This is deliberately separate from normal provisioning: adoption needs
        an explicit operator confirmation and an exact name/capacity match for
        every expected layer.
        """

        expected = f"recover:{spec.stack_id}"
        if confirmation != expected:
            raise ValueError(f"recovery confirmation must be exactly {expected!r}")
        manifest = store.load()
        if manifest is None:
            raise FileNotFoundError(f"stack manifest not found: {store.path}")
        if manifest.stack_id != spec.stack_id or manifest.capacity_id != spec.capacity_id:
            raise ValueError("manifest belongs to a different stack or capacity")
        if manifest.workspaces:
            raise ValueError("recovery is only allowed before any workspace was checkpointed")

        recovered: dict[str, WorkspaceRecord] = {}
        for layer in spec.layers:
            name = f"{spec.stack_id}-{layer}"
            workspace = await self.client.get_workspace_by_name(name)
            if workspace is None:
                raise ValueError(f"expected recovery workspace is missing: {name}")
            capacity_id = getattr(workspace, "capacity_id", None)
            if capacity_id and capacity_id != spec.capacity_id:
                raise ValueError(f"workspace is on the wrong capacity: {name}")
            recovered[layer] = WorkspaceRecord(
                layer=layer,
                name=name,
                workspace_id=workspace.id,
                created=True,
            )

        manifest.workspaces = recovered
        manifest.status = "ready"
        manifest.error = None
        store.save(manifest)
        return manifest

    async def bootstrap_items(
        self, store: ManifestStore, layer_roots: dict[str, Path]
    ) -> StackManifest:
        """Upload item directories, checkpointing each successful create.

        Each immediate child directory must use Fabric's source-control shape,
        ``<display-name>.<ItemType>``. Existing items are never adopted: only
        resources created and recorded by this manifest may be resumed.
        """

        manifest = store.load()
        if manifest is None:
            raise FileNotFoundError(f"stack manifest not found: {store.path}")
        if manifest.status != "ready":
            raise ValueError("item bootstrap requires a ready stack")
        unknown = set(layer_roots) - set(manifest.workspaces)
        if unknown:
            raise ValueError(f"unknown manifest layers: {', '.join(sorted(unknown))}")

        for layer, root in layer_roots.items():
            root = Path(root).resolve()
            if not root.is_dir():
                raise ValueError(f"layer root not found: {root}")
            record = manifest.workspaces[layer]
            candidates: list[tuple[str, str, Path]] = []
            for item_dir in sorted(path for path in root.iterdir() if path.is_dir()):
                name, separator, item_type = item_dir.name.rpartition(".")
                if not separator or not name or not item_type:
                    continue
                candidates.append((name, item_type, item_dir))

            for name, item_type, item_dir in candidates:
                key = f"{item_type}:{name}"
                if key in record.items:
                    continue
                existing = await self.client.get_item_by_name(
                    name, item_type, workspace_id=record.workspace_id
                )
                if existing is not None:
                    raise ValueError(
                        f"item already exists but is not manifest-owned: {layer}/{key}"
                    )
                created = await self.client.upload_item(
                    item_dir, item_type, workspace_id=record.workspace_id
                )
                record.items[key] = ItemRecord(
                    name=name,
                    item_type=item_type,
                    item_id=created.id,
                    source_path=str(item_dir),
                )
                store.save(manifest)
        return manifest

    async def recover_created_items(
        self,
        store: ManifestStore,
        layer_roots: dict[str, Path],
        *,
        confirmation: str,
    ) -> StackManifest:
        """Checkpoint exact-name items accepted after a lost create response."""

        manifest = store.load()
        if manifest is None:
            raise FileNotFoundError(f"stack manifest not found: {store.path}")
        expected = f"recover-items:{manifest.stack_id}"
        if confirmation != expected:
            raise ValueError(f"item recovery confirmation must be exactly {expected!r}")
        unknown = set(layer_roots) - set(manifest.workspaces)
        if unknown:
            raise ValueError(f"unknown manifest layers: {', '.join(sorted(unknown))}")

        recovered = 0
        for layer, root in layer_roots.items():
            root = Path(root).resolve()
            if not root.is_dir():
                raise ValueError(f"layer root not found: {root}")
            record = manifest.workspaces[layer]
            for item_dir in sorted(path for path in root.iterdir() if path.is_dir()):
                name, separator, item_type = item_dir.name.rpartition(".")
                if not separator or not name or not item_type:
                    continue
                key = f"{item_type}:{name}"
                if key in record.items:
                    continue
                existing = await self.client.get_item_by_name(
                    name, item_type, workspace_id=record.workspace_id
                )
                if existing is None:
                    continue
                record.items[key] = ItemRecord(
                    name=name,
                    item_type=item_type,
                    item_id=existing.id,
                    source_path=str(item_dir),
                )
                recovered += 1
                store.save(manifest)
        if recovered == 0:
            raise ValueError("no matching uncheckpointed items found to recover")
        return manifest

    async def teardown(self, store: ManifestStore, *, confirmation: str) -> StackManifest:
        manifest = store.load()
        if manifest is None:
            raise FileNotFoundError(f"stack manifest not found: {store.path}")
        expected = f"delete:{manifest.stack_id}"
        if confirmation != expected:
            raise ValueError(f"teardown confirmation must be exactly {expected!r}")

        manifest.status = "deleting"
        store.save(manifest)
        for record in reversed(list(manifest.workspaces.values())):
            if not record.created or record.deleted_at is not None:
                continue
            await self.client.delete_workspace(record.workspace_id)
            record.deleted_at = datetime.now(UTC).isoformat()
            store.save(manifest)
        manifest.status = "deleted"
        store.save(manifest)
        return manifest
