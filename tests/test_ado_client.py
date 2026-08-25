"""Tests for the new ADOClient methods (linked-mapping helper, repos, pipelines).

The azure-devops SDK clients are deep object trees, so these tests construct
a real ADOClient and then monkeypatch the SDK clients on the instance. This
isolates the wiring logic (argument shape, branch logic, polling state
transitions) from the network.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from data_platform_agents.build.tools.ado_tools import ADOClient


@pytest.fixture
def client(monkeypatch):
    """An ADOClient with PAT/env set; underlying SDK left to be patched per-test."""
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", "https://dev.azure.com/test")
    monkeypatch.setenv("AZURE_DEVOPS_PROJECT", "Project")
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "fake-pat")
    return ADOClient()


# =============================================================================
# get_linked_mapping_paths
# =============================================================================


class TestGetLinkedMappingPaths:
    def test_extracts_paths_from_description_text(self, client):
        wit = MagicMock()
        wit.get_work_item.return_value = MagicMock(
            fields={
                "System.Description": (
                    "See <a href='/repos/x/design/mapping/gold/dimension/d_contact.MD'>spec</a> "
                    "and also design/mapping/silver/sharepoint/m_product.md for related fields."
                )
            },
            relations=[],
        )
        client._wit_client = wit
        paths = client.get_linked_mapping_paths(work_item_id=100)
        assert "design/mapping/gold/dimension/d_contact.MD" in paths
        assert "design/mapping/silver/sharepoint/m_product.md" in paths

    def test_extracts_paths_from_relations(self, client):
        wit = MagicMock()
        rel = MagicMock()
        rel.url = (
            "https://dev.azure.com/o/_apis/git/repositories/x/items?"
            "path=design/mapping/gold/fact/f_sales.MD"
        )
        wit.get_work_item.return_value = MagicMock(
            fields={"System.Description": ""},
            relations=[rel],
        )
        client._wit_client = wit
        paths = client.get_linked_mapping_paths(work_item_id=200)
        assert "design/mapping/gold/fact/f_sales.MD" in paths

    def test_deduplicates_paths(self, client):
        wit = MagicMock()
        wit.get_work_item.return_value = MagicMock(
            fields={
                "System.Description": (
                    "design/mapping/gold/d_a.MD and design/mapping/gold/d_a.MD again"
                )
            },
            relations=[],
        )
        client._wit_client = wit
        paths = client.get_linked_mapping_paths(work_item_id=1)
        assert paths == ["design/mapping/gold/d_a.MD"]

    def test_returns_empty_when_no_mapping_references(self, client):
        wit = MagicMock()
        wit.get_work_item.return_value = MagicMock(
            fields={"System.Description": "Just text about something else"},
            relations=[],
        )
        client._wit_client = wit
        assert client.get_linked_mapping_paths(work_item_id=999) == []


# =============================================================================
# Git repos
# =============================================================================


class TestGitRepos:
    def test_get_repository_id(self, client):
        git = MagicMock()
        r1 = MagicMock(name="r1")
        r1.name = "data-platform"
        r1.id = "guid-1"
        r2 = MagicMock(name="r2")
        r2.name = "other"
        r2.id = "guid-2"
        git.get_repositories.return_value = [r1, r2]
        client._git_client = git

        assert client.get_repository_id("data-platform") == "guid-1"

    def test_get_repository_id_missing_raises(self, client):
        git = MagicMock()
        git.get_repositories.return_value = []
        client._git_client = git
        with pytest.raises(ValueError, match="Repository not found"):
            client.get_repository_id("missing")

    def test_get_branch_head_returns_object_id(self, client):
        git = MagicMock()
        ref = MagicMock()
        ref.name = "refs/heads/main"
        ref.object_id = "abc123"
        git.get_refs.return_value = [ref]
        client._git_client = git

        assert client.get_branch_head("repo-id", "main") == "abc123"

    def test_get_branch_head_unknown_branch_raises(self, client):
        git = MagicMock()
        git.get_refs.return_value = []
        client._git_client = git
        with pytest.raises(ValueError, match="Branch not found"):
            client.get_branch_head("repo-id", "nope")

    def test_create_branch_uses_zero_old_sha(self, client):
        git = MagicMock()
        # The internal get_branch_head call
        head_ref = MagicMock()
        head_ref.name = "refs/heads/main"
        head_ref.object_id = "head-sha"
        git.get_refs.return_value = [head_ref]
        # update_refs result
        ok = MagicMock(success=True)
        git.update_refs.return_value = [ok]
        client._git_client = git

        sha = client.create_branch("repo-id", "feat/x", from_branch="main")
        assert sha == "head-sha"
        update = git.update_refs.call_args.kwargs["ref_updates"][0]
        assert update.name == "refs/heads/feat/x"
        assert update.old_object_id == "0" * 40  # 40 zeros = new branch marker
        assert update.new_object_id == "head-sha"

    def test_create_branch_failure_raises_with_message(self, client):
        git = MagicMock()
        head_ref = MagicMock()
        head_ref.name = "refs/heads/main"
        head_ref.object_id = "head-sha"
        git.get_refs.return_value = [head_ref]
        fail = MagicMock(success=False, custom_message="branch already exists")
        git.update_refs.return_value = [fail]
        client._git_client = git

        with pytest.raises(RuntimeError, match="branch already exists"):
            client.create_branch("repo-id", "existing")

    def test_commit_files_distinguishes_add_edit_delete(self, client):
        git = MagicMock()
        # Branch head
        head_ref = MagicMock()
        head_ref.name = "refs/heads/main"
        head_ref.object_id = "head"
        git.get_refs.return_value = [head_ref]

        # First get_item call: file_a exists; second: file_b 404s
        def get_item_side_effect(*a, **k):
            if k.get("path") == "existing.yaml":
                return MagicMock()
            raise Exception("not found")
        git.get_item.side_effect = get_item_side_effect

        # create_push response
        push_result = MagicMock()
        push_result.commits = [MagicMock(commit_id="new-sha")]
        git.create_push.return_value = push_result

        client._git_client = git
        files = {
            "existing.yaml": b"updated\n",   # -> edit
            "new.yaml": b"new\n",            # -> add
            "remove.yaml": b"",              # -> delete
        }
        sha = client.commit_files(
            repo_id="r", branch="main", files=files, message="msg"
        )
        assert sha == "new-sha"

        # Inspect the push that was sent
        push = git.create_push.call_args.kwargs["push"]
        commit = push.commits[0]
        changes_by_path = {c["item"]["path"]: c for c in commit.changes}
        assert changes_by_path["existing.yaml"]["changeType"] == "edit"
        assert changes_by_path["new.yaml"]["changeType"] == "add"
        assert changes_by_path["remove.yaml"]["changeType"] == "delete"
        # delete should NOT carry newContent
        assert "newContent" not in changes_by_path["remove.yaml"]
        # adds/edits should be base64
        assert changes_by_path["new.yaml"]["newContent"]["contentType"] == "base64encoded"


# =============================================================================
# Pull requests
# =============================================================================


class TestPullRequests:
    def test_open_pull_request_links_work_items_and_returns_id(self, client):
        git = MagicMock()
        created = MagicMock(pull_request_id=42)
        git.create_pull_request.return_value = created
        client._git_client = git

        pr_id = client.open_pull_request(
            repo_id="r",
            source_branch="feat",
            target_branch="main",
            title="Add d_x",
            description="body",
            work_item_ids=[12345, 67890],
        )
        assert pr_id == 42
        sent = git.create_pull_request.call_args.kwargs["git_pull_request_to_create"]
        assert sent.source_ref_name == "refs/heads/feat"
        assert sent.target_ref_name == "refs/heads/main"
        assert sent.title == "Add d_x"
        assert [w["id"] for w in sent.work_item_refs] == ["12345", "67890"]

    def test_open_pull_request_with_auto_complete_calls_update(self, client):
        git = MagicMock()
        git.create_pull_request.return_value = MagicMock(pull_request_id=42)
        client._git_client = git

        client.open_pull_request(
            repo_id="r",
            source_branch="feat",
            target_branch="main",
            title="t",
            auto_complete_with="spn-object-id",
        )
        # update_pull_request should have been called with the auto_complete_set_by field
        update_kwargs = git.update_pull_request.call_args.kwargs
        update = update_kwargs["git_pull_request_to_update"]
        assert update.auto_complete_set_by == {"id": "spn-object-id"}
        assert update.completion_options["deleteSourceBranch"] is True

    def test_comment_on_pull_request_creates_text_thread(self, client):
        git = MagicMock()
        client._git_client = git
        client.comment_on_pull_request(
            repo_id="r", pull_request_id=10, content="hello"
        )
        thread = git.create_thread.call_args.kwargs["comment_thread"]
        assert thread.comments[0].content == "hello"
        assert thread.comments[0].comment_type == "text"


# =============================================================================
# Pipelines
# =============================================================================


class TestPipelines:
    def test_get_pipeline_id(self, client):
        plc = MagicMock()
        a = MagicMock(id=1)
        a.name = "fabric-workspaces-deployment"
        b = MagicMock(id=2)
        b.name = "developer-workspace-deployment"
        plc.list_pipelines.return_value = [a, b]
        client._pipelines_client = plc

        assert client.get_pipeline_id("developer-workspace-deployment") == 2

    def test_get_pipeline_id_missing_raises(self, client):
        plc = MagicMock()
        plc.list_pipelines.return_value = []
        client._pipelines_client = plc
        with pytest.raises(ValueError, match="Pipeline not found"):
            client.get_pipeline_id("missing")

    def test_run_pipeline_passes_branch_and_template_params(self, client):
        plc = MagicMock()
        p = MagicMock(id=99)
        p.name = "developer-workspace-deployment"
        plc.list_pipelines.return_value = [p]
        plc.run_pipeline.return_value = MagicMock(id=555)
        client._pipelines_client = plc

        run_id = client.run_pipeline(
            pipeline_name="developer-workspace-deployment",
            branch="feat/x",
            template_parameters={"devSuffix": "alice"},
            variables={"foo": "bar"},
        )
        assert run_id == 555
        params = plc.run_pipeline.call_args.kwargs["run_parameters"]
        assert params.resources["repositories"]["self"]["refName"] == "refs/heads/feat/x"
        assert params.template_parameters == {"devSuffix": "alice"}
        assert params.variables == {"foo": {"value": "bar"}}

    def test_get_pipeline_run_returns_state_dict(self, client):
        plc = MagicMock()
        p = MagicMock(id=99)
        p.name = "px"
        plc.list_pipelines.return_value = [p]
        plc.get_run.return_value = MagicMock(
            id=10, state="completed", result="succeeded",
            created_date="2026-05-13T10:00:00Z", finished_date="2026-05-13T10:05:00Z",
        )
        client._pipelines_client = plc

        info = client.get_pipeline_run("px", run_id=10)
        assert info["state"] == "completed"
        assert info["result"] == "succeeded"
        assert info["finished_date"] == "2026-05-13T10:05:00Z"

    def test_wait_for_pipeline_run_polls_until_completion(self, client, monkeypatch):
        plc = MagicMock()
        p = MagicMock(id=99)
        p.name = "px"
        plc.list_pipelines.return_value = [p]

        # First call inProgress, second call completed
        plc.get_run.side_effect = [
            MagicMock(id=10, state="inProgress", result=None,
                      created_date="x", finished_date=None),
            MagicMock(id=10, state="completed", result="succeeded",
                      created_date="x", finished_date="y"),
        ]
        client._pipelines_client = plc
        monkeypatch.setattr(time, "sleep", lambda s: None)

        info = client.wait_for_pipeline_run("px", run_id=10, poll_interval_seconds=0, timeout_seconds=60)
        assert info["state"] == "completed"
        assert info["result"] == "succeeded"
        assert plc.get_run.call_count == 2

    def test_wait_for_pipeline_run_times_out(self, client, monkeypatch):
        plc = MagicMock()
        p = MagicMock(id=99)
        p.name = "px"
        plc.list_pipelines.return_value = [p]
        plc.get_run.return_value = MagicMock(
            id=10, state="inProgress", result=None,
            created_date="x", finished_date=None,
        )
        client._pipelines_client = plc

        # Make time.time() jump past the timeout immediately
        clock = iter([0.0, 9999.0, 9999.0])
        monkeypatch.setattr(time, "time", lambda: next(clock))
        monkeypatch.setattr(time, "sleep", lambda s: None)

        info = client.wait_for_pipeline_run("px", run_id=10, timeout_seconds=1, poll_interval_seconds=0)
        assert info["result"] == "timeout"
