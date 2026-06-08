"""Tests for EndToEndTableWorkflow._route_yaml_for_upload (ADO #56292).

The workflow's silver routing is deterministic — it reads the generated
yaml_config, writes the file to ``datalake/inputs/silver/{source_system}/`` in
the repo, and populates ``yaml_uploads`` with the matching Files/-relative
remote path. These tests exercise the helper in isolation (no LLM calls).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from data_platform_agents.core.base_agent import AgentContext
from data_platform_agents.build.workflows.end_to_end_table import EndToEndTableWorkflow


@pytest.fixture
def workflow():
    # Runtime is only consulted for agent invocations; the routing helper is
    # deterministic, so we can pass a sentinel.
    return EndToEndTableWorkflow(runtime=None)  # type: ignore[arg-type]


def _ctx(tmp_path: Path, yaml_config: str, table_name: str = "annual_targets_bdt", layer: str = "silver") -> AgentContext:
    return AgentContext(
        workflow_id="wf-test",
        artifacts={
            "repo_path": str(tmp_path),
            "table_name": table_name,
            "layer": layer,
            "yaml_config": yaml_config,
        },
    )


SILVER_SHAREPOINT_YAML = """\
name: annual_targets_bdt
layer: silver
target_schema: sharepoint
extensions:
  source_system: sharepoint
sources:
  - name: src
    catalog: silver
    schema: bronze_sharepoint
    table: annual_targets_bdt
"""

SILVER_SALESFORCE_YAML = """\
name: account
layer: silver
target_schema: salesforce
extensions:
  source_system: salesforce
"""

GOLD_DIM_YAML = """\
name: d_contact
layer: gold
target_schema: dimension
"""


class TestRouteYamlForUpload:
    def test_silver_sharepoint_routes_to_sharepoint_subdir(self, workflow, tmp_path: Path):
        ctx = _ctx(tmp_path, SILVER_SHAREPOINT_YAML)

        ok, detail = workflow._route_yaml_for_upload(ctx)
        assert ok, detail

        uploads = ctx.artifacts["yaml_uploads"]
        assert len(uploads) == 1
        spec = uploads[0]
        assert spec["layer"] == "silver"
        assert spec["remote_path"] == "inputs/silver/sharepoint/annual_targets_bdt.yaml"

        local = Path(spec["local_path"])
        assert local == tmp_path / "datalake/inputs/silver/sharepoint/annual_targets_bdt.yaml"
        assert local.exists()
        # And the file written matches the generated YAML.
        assert local.read_text() == SILVER_SHAREPOINT_YAML

    def test_silver_salesforce_routes_to_salesforce_subdir(self, workflow, tmp_path: Path):
        ctx = _ctx(tmp_path, SILVER_SALESFORCE_YAML, table_name="account")
        ok, _ = workflow._route_yaml_for_upload(ctx)
        assert ok
        assert (
            ctx.artifacts["yaml_uploads"][0]["remote_path"]
            == "inputs/silver/salesforce/account.yaml"
        )

    def test_silver_missing_source_system_fails(self, workflow, tmp_path: Path):
        bad = "name: foo\nlayer: silver\nextensions: {}\n"
        ctx = _ctx(tmp_path, bad, table_name="foo")
        ok, detail = workflow._route_yaml_for_upload(ctx)
        assert not ok
        assert "source_system" in detail

    def test_silver_disallowed_source_system_fails(self, workflow, tmp_path: Path):
        bad = "name: foo\nlayer: silver\nextensions:\n  source_system: snowflake\n"
        ctx = _ctx(tmp_path, bad, table_name="foo")
        ok, detail = workflow._route_yaml_for_upload(ctx)
        assert not ok
        assert "snowflake" in detail or "allowed" in detail

    def test_gold_routes_to_target_schema_subdir(self, workflow, tmp_path: Path):
        ctx = _ctx(tmp_path, GOLD_DIM_YAML, table_name="d_contact", layer="gold")
        ok, _ = workflow._route_yaml_for_upload(ctx)
        assert ok
        assert (
            ctx.artifacts["yaml_uploads"][0]["remote_path"]
            == "inputs/gold/dimension/d_contact.yaml"
        )

    def test_missing_yaml_config_fails(self, workflow, tmp_path: Path):
        ctx = AgentContext(
            workflow_id="x",
            artifacts={"repo_path": str(tmp_path), "table_name": "n", "layer": "silver"},
        )
        ok, detail = workflow._route_yaml_for_upload(ctx)
        assert not ok and "yaml_config" in detail

    def test_missing_repo_path_fails(self, workflow, tmp_path: Path):
        ctx = AgentContext(
            workflow_id="x",
            artifacts={"yaml_config": SILVER_SHAREPOINT_YAML, "layer": "silver"},
        )
        ok, detail = workflow._route_yaml_for_upload(ctx)
        assert not ok and "repo_path" in detail
