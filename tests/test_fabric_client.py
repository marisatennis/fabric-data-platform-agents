"""Tests for the new FabricClient methods (workspaces, items, OneLake Files).

Uses respx to mock httpx requests. Authentication is faked by patching the
DefaultAzureCredential token call.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

from data_platform_agents.build.tools.fabric_tools import (
    FABRIC_API_BASE,
    FabricClient,
    ItemInfo,
    ONELAKE_API_BASE,
    WorkspaceInfo,
)


# =============================================================================
# Shared fixtures
# =============================================================================


@pytest.fixture
def client(monkeypatch):
    """A FabricClient with auth + token-fetch fully mocked."""
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "ws-default")
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", "lh-default")
    fake_token = MagicMock()
    fake_token.token = "fake-token"
    with patch("data_platform_agents.build.tools.fabric_tools.DefaultAzureCredential") as cred:
        cred.return_value.get_token.return_value = fake_token
        yield FabricClient()


# =============================================================================
# Workspaces
# =============================================================================


class TestListWorkspaces:
    @pytest.mark.asyncio
    @respx.mock
    async def test_returns_workspace_info_list(self, client):
        respx.get(f"{FABRIC_API_BASE}/workspaces").mock(
            return_value=httpx.Response(
                200,
                json={
                    "value": [
                        {"id": "w1", "displayName": "bronze-dev", "capacityId": "cap-1"},
                        {"id": "w2", "displayName": "silver-dev", "capacityId": "cap-1",
                         "description": "silver layer"},
                    ]
                },
            )
        )
        result = await client.list_workspaces()
        assert len(result) == 2
        assert isinstance(result[0], WorkspaceInfo)
        assert result[0].id == "w1"
        assert result[0].name == "bronze-dev"
        assert result[0].capacity_id == "cap-1"
        assert result[1].description == "silver layer"

    @pytest.mark.asyncio
    @respx.mock
    async def test_empty_value_returns_empty_list(self, client):
        respx.get(f"{FABRIC_API_BASE}/workspaces").mock(
            return_value=httpx.Response(200, json={"value": []})
        )
        result = await client.list_workspaces()
        assert result == []


class TestGetWorkspaceByName:
    @pytest.mark.asyncio
    @respx.mock
    async def test_returns_match(self, client):
        respx.get(f"{FABRIC_API_BASE}/workspaces").mock(
            return_value=httpx.Response(
                200, json={"value": [
                    {"id": "w1", "displayName": "bronze-dev"},
                    {"id": "w2", "displayName": "silver-dev"},
                ]}
            )
        )
        ws = await client.get_workspace_by_name("silver-dev")
        assert ws is not None
        assert ws.id == "w2"

    @pytest.mark.asyncio
    @respx.mock
    async def test_returns_none_when_missing(self, client):
        respx.get(f"{FABRIC_API_BASE}/workspaces").mock(
            return_value=httpx.Response(200, json={"value": []})
        )
        assert await client.get_workspace_by_name("nope") is None


class TestCreateWorkspace:
    @pytest.mark.asyncio
    @respx.mock
    async def test_posts_payload_and_returns_info(self, client):
        route = respx.post(f"{FABRIC_API_BASE}/workspaces").mock(
            return_value=httpx.Response(
                200, json={"id": "new-ws", "displayName": "agent-pool-1-silver"}
            )
        )
        result = await client.create_workspace(
            name="agent-pool-1-silver", capacity_id="cap-x", description="agent silver"
        )
        assert route.called
        sent = route.calls[0].request.read().decode()
        assert "agent-pool-1-silver" in sent
        assert "cap-x" in sent
        assert result.id == "new-ws"
        assert result.capacity_id == "cap-x"


class TestDeleteWorkspace:
    @pytest.mark.asyncio
    @respx.mock
    async def test_204_succeeds(self, client):
        respx.delete(f"{FABRIC_API_BASE}/workspaces/w1").mock(
            return_value=httpx.Response(204)
        )
        await client.delete_workspace("w1")  # should not raise

    @pytest.mark.asyncio
    @respx.mock
    async def test_404_is_idempotent(self, client):
        respx.delete(f"{FABRIC_API_BASE}/workspaces/missing").mock(
            return_value=httpx.Response(404, json={"error": "not found"})
        )
        await client.delete_workspace("missing")  # silent on 404

    @pytest.mark.asyncio
    @respx.mock
    async def test_other_errors_raise(self, client):
        respx.delete(f"{FABRIC_API_BASE}/workspaces/w1").mock(
            return_value=httpx.Response(500, json={"error": "boom"})
        )
        with pytest.raises(httpx.HTTPStatusError):
            await client.delete_workspace("w1")


# =============================================================================
# Items
# =============================================================================


class TestListItems:
    @pytest.mark.asyncio
    @respx.mock
    async def test_lists_all_items_when_no_filter(self, client):
        respx.get(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(
                200, json={"value": [
                    {"id": "i1", "displayName": "silver-orch", "type": "Notebook"},
                    {"id": "i2", "displayName": "silver", "type": "Lakehouse"},
                ]}
            )
        )
        items = await client.list_items()
        assert len(items) == 2
        assert items[0].type == "Notebook"
        assert items[1].name == "silver"

    @pytest.mark.asyncio
    @respx.mock
    async def test_passes_type_filter_as_query_param(self, client):
        route = respx.get(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(200, json={"value": []})
        )
        await client.list_items(item_type="Notebook")
        assert route.called
        assert route.calls[0].request.url.params.get("type") == "Notebook"

    @pytest.mark.asyncio
    @respx.mock
    async def test_workspace_id_override(self, client):
        respx.get(f"{FABRIC_API_BASE}/workspaces/other/items").mock(
            return_value=httpx.Response(200, json={"value": []})
        )
        result = await client.list_items(workspace_id="other")
        assert result == []


class TestUploadItem:
    @pytest.mark.asyncio
    @respx.mock
    async def test_packages_directory_contents_as_base64_parts(self, client, tmp_path):
        item_dir = tmp_path / "my.Notebook"
        item_dir.mkdir()
        (item_dir / "notebook-content.py").write_text("# hello")
        (item_dir / "subdir").mkdir()
        (item_dir / "subdir" / "extra.txt").write_text("extra")
        (item_dir / "__pycache__").mkdir()
        (item_dir / "__pycache__" / "skip.pyc").write_bytes(b"\x00\x00")
        (item_dir / ".dotfile").write_text("skip")

        route = respx.post(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(
                200, json={"id": "uploaded-id", "displayName": "my"}
            )
        )
        result = await client.upload_item(item_dir=item_dir, item_type="Notebook")

        assert result.id == "uploaded-id"
        assert route.called
        import json as _json
        body = _json.loads(route.calls[0].request.read().decode())
        assert body["type"] == "Notebook"
        part_paths = [p["path"] for p in body["definition"]["parts"]]
        assert "notebook-content.py" in part_paths
        assert "subdir/extra.txt" in part_paths
        # Skipped files should not appear
        assert not any("__pycache__" in p for p in part_paths)
        assert not any(p.startswith(".") for p in part_paths)
        # All parts should be base64-encoded
        assert all(p["payloadType"] == "InlineBase64" for p in body["definition"]["parts"])

    @pytest.mark.asyncio
    async def test_missing_directory_raises(self, client, tmp_path):
        with pytest.raises(ValueError, match="not found"):
            await client.upload_item(item_dir=tmp_path / "missing", item_type="Notebook")

    @pytest.mark.asyncio
    @respx.mock
    async def test_waits_for_long_running_create(self, client, tmp_path):
        item_dir = tmp_path / "my.Environment"
        item_dir.mkdir()
        (item_dir / "definition.json").write_text("{}")
        operation_url = f"{FABRIC_API_BASE}/operations/op-1"
        respx.post(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(202, headers={"Location": operation_url})
        )
        respx.get(operation_url).mock(
            side_effect=[
                httpx.Response(200, json={"status": "Running"}, headers={"Retry-After": "0.1"}),
                httpx.Response(200, json={"status": "Succeeded"}),
            ]
        )
        respx.get(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(
                200,
                json={
                    "value": [
                        {"id": "environment-id", "displayName": "my", "type": "Environment"}
                    ]
                },
            )
        )

        result = await client.upload_item(item_dir=item_dir, item_type="Environment")

        assert result.id == "environment-id"


class TestUpsertItem:
    @pytest.mark.asyncio
    @respx.mock
    async def test_creates_when_missing(self, client, tmp_path):
        item_dir = tmp_path / "new.Notebook"
        item_dir.mkdir()
        (item_dir / "notebook-content.py").write_text("# new")

        # List returns nothing -> direct upload, no delete
        respx.get(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(200, json={"value": []})
        )
        post_route = respx.post(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(200, json={"id": "i1", "displayName": "new"})
        )
        result = await client.upsert_item(item_dir=item_dir, item_type="Notebook")
        assert result.id == "i1"
        assert post_route.called

    @pytest.mark.asyncio
    @respx.mock
    async def test_replaces_when_existing(self, client, tmp_path):
        item_dir = tmp_path / "existing.Notebook"
        item_dir.mkdir()
        (item_dir / "notebook-content.py").write_text("# replaced")

        # List finds an existing item with the same name
        respx.get(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(
                200, json={"value": [
                    {"id": "old-id", "displayName": "existing", "type": "Notebook"},
                ]}
            )
        )
        delete_route = respx.delete(
            f"{FABRIC_API_BASE}/workspaces/ws-default/items/old-id"
        ).mock(return_value=httpx.Response(204))
        post_route = respx.post(f"{FABRIC_API_BASE}/workspaces/ws-default/items").mock(
            return_value=httpx.Response(200, json={"id": "new-id", "displayName": "existing"})
        )
        result = await client.upsert_item(item_dir=item_dir, item_type="Notebook")

        assert delete_route.called
        assert post_route.called
        assert result.id == "new-id"


class TestDeleteItem:
    @pytest.mark.asyncio
    @respx.mock
    async def test_204_succeeds(self, client):
        respx.delete(f"{FABRIC_API_BASE}/workspaces/ws-default/items/i1").mock(
            return_value=httpx.Response(204)
        )
        await client.delete_item("i1")  # no exception

    @pytest.mark.asyncio
    @respx.mock
    async def test_404_is_idempotent(self, client):
        respx.delete(f"{FABRIC_API_BASE}/workspaces/ws-default/items/missing").mock(
            return_value=httpx.Response(404)
        )
        await client.delete_item("missing")  # silent


# =============================================================================
# OneLake Files upload
# =============================================================================


class TestUploadToLakehouseFiles:
    @pytest.mark.asyncio
    @respx.mock
    async def test_three_step_dfs_upload(self, client, tmp_path):
        local = tmp_path / "customer.yaml"
        local.write_text("name: customer\nschema: silver\n")

        base_url = (
            f"{ONELAKE_API_BASE}/ws-default/lh-default/Files/inputs/silver/customer.yaml"
        )
        create = respx.put(base_url).mock(return_value=httpx.Response(201))
        append = respx.patch(base_url).mock(return_value=httpx.Response(202))

        await client.upload_to_lakehouse_files(
            local_path=local,
            remote_path="inputs/silver/customer.yaml",
        )

        assert create.called
        # Two PATCHes: append + flush. Both go through the same route mock.
        assert append.call_count == 2
        # The append call should have the file bytes
        append_call = append.calls[0]
        assert append_call.request.read() == local.read_bytes()
        # The flush call carries position == file length
        flush_call = append.calls[1]
        assert flush_call.request.url.params.get("action") == "flush"
        assert flush_call.request.url.params.get("position") == str(len(local.read_bytes()))

    @pytest.mark.asyncio
    async def test_missing_local_file_raises(self, client, tmp_path):
        with pytest.raises(ValueError, match="not found"):
            await client.upload_to_lakehouse_files(
                local_path=tmp_path / "ghost.yaml", remote_path="x.yaml"
            )

    @pytest.mark.asyncio
    @respx.mock
    async def test_strips_leading_slash_from_remote_path(self, client, tmp_path):
        local = tmp_path / "x"
        local.write_text("y")
        base = f"{ONELAKE_API_BASE}/ws-default/lh-default/Files/some/path.txt"
        respx.put(base).mock(return_value=httpx.Response(201))
        respx.patch(base).mock(return_value=httpx.Response(202))
        await client.upload_to_lakehouse_files(local_path=local, remote_path="/some/path.txt")


class TestUploadDirectoryToLakehouseFiles:
    @pytest.mark.asyncio
    @respx.mock
    async def test_recursive_upload_skips_pycache_and_dotfiles(self, client, tmp_path):
        d = tmp_path / "yamls"
        d.mkdir()
        (d / "a.yaml").write_text("a")
        (d / "sub").mkdir()
        (d / "sub" / "b.yaml").write_text("b")
        (d / "__pycache__").mkdir()
        (d / "__pycache__" / "skip.pyc").write_text("nope")
        (d / ".hidden").write_text("nope")

        # Match any URL under the base prefix (each file is a unique path)
        respx.put(host="onelake.dfs.fabric.microsoft.com").mock(
            return_value=httpx.Response(201)
        )
        respx.patch(host="onelake.dfs.fabric.microsoft.com").mock(
            return_value=httpx.Response(202)
        )

        count = await client.upload_directory_to_lakehouse_files(
            local_dir=d, remote_prefix="inputs"
        )
        assert count == 2  # a.yaml + sub/b.yaml; __pycache__ and dotfile skipped
