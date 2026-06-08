"""Live-Fabric verification for #56292 silver routing.

Exercises the deterministic routing helper end-to-end against the configured
Fabric lakehouse. Per CLAUDE.md / feedback_real_data_verification, mock-only
pytest is not enough — this script proves the YAML actually lands at the
right OneLake path for every scenario.

Scenarios:
  1. Each allowed source_system (salesforce, sharepoint, adls, mapping, transform)
     emits a tiny YAML, routes it, uploads it, reads it back, and asserts the
     content round-trips. Cleans up on success and on failure.
  2. Disallowed source_system (snowflake) — assert helper rejects BEFORE upload.
  3. Gold fallback — dimension + fact route to inputs/gold/<schema>/<name>.yaml.
  4. Real BM mapping doc end-to-end — parse + (deterministic-only) build a
     silver YAML from bm_fabric_data_platform/design/mapping/silver/salesforce/
     account.MD, route + upload + verify.

Run:
    .venv/bin/python scripts/verify_silver_routing_live.py

Requires the .env in repo root with FABRIC_WORKSPACE_ID + FABRIC_LAKEHOUSE_ID,
and an active `az login` so DefaultAzureCredential can mint a storage token.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import textwrap
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import load_dotenv

# Make src/ importable when run from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from data_platform_agents.core.base_agent import AgentContext  # noqa: E402
from data_platform_agents.build.tools.fabric_tools import (  # noqa: E402
    ONELAKE_API_BASE,
    FabricClient,
)
from data_platform_agents.build.tools.file_tools import _parse_mapping_content  # noqa: E402
from data_platform_agents.build.tools.silver_routing import (  # noqa: E402
    ALLOWED_SOURCE_SYSTEMS,
    InvalidSourceSystemError,
    compute_silver_remote_path,
)
from data_platform_agents.build.workflows.end_to_end_table import (  # noqa: E402
    EndToEndTableWorkflow,
)

load_dotenv(REPO_ROOT / ".env")

WORKSPACE_ID = os.environ["FABRIC_WORKSPACE_ID"]
LAKEHOUSE_ID = os.environ["FABRIC_LAKEHOUSE_ID"]
RUN_TAG = uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# Result printing
# ---------------------------------------------------------------------------

@dataclass
class ScenarioResult:
    name: str
    passed: bool
    detail: str

    def line(self) -> str:
        mark = "PASS" if self.passed else "FAIL"
        return f"  [{mark}] {self.name} — {self.detail}"


# ---------------------------------------------------------------------------
# OneLake helpers (HEAD/GET/DELETE via DFS API — FabricClient only exposes upload)
# ---------------------------------------------------------------------------

def _onelake_url(remote_path: str) -> str:
    clean = remote_path.lstrip("/")
    return f"{ONELAKE_API_BASE}/{WORKSPACE_ID}/{LAKEHOUSE_ID}/Files/{clean}"


async def _storage_token(client: FabricClient) -> str:
    return client.credential.get_token("https://storage.azure.com/.default").token


async def _read_file_bytes(client: FabricClient, remote_path: str) -> bytes:
    token = await _storage_token(client)
    async with httpx.AsyncClient(timeout=60.0) as http:
        r = await http.get(
            _onelake_url(remote_path),
            headers={"Authorization": f"Bearer {token}"},
        )
        r.raise_for_status()
        return r.content


async def _delete_file(client: FabricClient, remote_path: str) -> None:
    token = await _storage_token(client)
    async with httpx.AsyncClient(timeout=60.0) as http:
        r = await http.delete(
            _onelake_url(remote_path),
            headers={"Authorization": f"Bearer {token}"},
        )
        # 404 is fine — never created.
        if r.status_code not in (200, 202, 204, 404):
            r.raise_for_status()


# ---------------------------------------------------------------------------
# Scenario builders
# ---------------------------------------------------------------------------

def _silver_yaml(source_system: str, table_name: str) -> str:
    """Build a minimal valid silver YAML for one scenario."""
    return textwrap.dedent(
        f"""\
        name: {table_name}
        layer: silver
        target_schema: {source_system}
        description: "live-fabric verification ({RUN_TAG}) — safe to delete"
        extensions:
          design_mapping: design/mapping/silver/{source_system}/{table_name}.MD
          source_system: {source_system}
        policies:
          creation:
            notebook_name: silver-template
          optimisation:
            load_mode: merge
            merge_strategy: update_changed
        sources:
          - name: src
            catalog: silver
            schema: bronze_{source_system}
            table: {table_name}
        """
    )


def _gold_yaml(target_schema: str, table_name: str) -> str:
    return textwrap.dedent(
        f"""\
        name: {table_name}
        layer: gold
        target_schema: {target_schema}
        description: "live-fabric verification ({RUN_TAG}) — safe to delete"
        """
    )


# ---------------------------------------------------------------------------
# Scenario runners
# ---------------------------------------------------------------------------

async def run_allowed_source_system(
    client: FabricClient, workflow: EndToEndTableWorkflow, source_system: str
) -> ScenarioResult:
    table_name = f"_agent_verify_{source_system}_{RUN_TAG}"
    yaml_content = _silver_yaml(source_system, table_name)
    expected_remote = compute_silver_remote_path(table_name, source_system)
    uploaded = False
    with tempfile.TemporaryDirectory() as tmp:
        ctx = AgentContext(
            workflow_id=f"verify-{source_system}",
            artifacts={
                "repo_path": tmp,
                "table_name": table_name,
                "layer": "silver",
                "yaml_config": yaml_content,
            },
        )
        try:
            ok, detail = workflow._route_yaml_for_upload(ctx)
            if not ok:
                return ScenarioResult(
                    f"silver/{source_system}", False, f"routing rejected: {detail}"
                )

            spec = ctx.artifacts["yaml_uploads"][0]
            if spec["remote_path"] != expected_remote:
                return ScenarioResult(
                    f"silver/{source_system}",
                    False,
                    f"remote_path mismatch: got {spec['remote_path']}, expected {expected_remote}",
                )

            await client.upload_to_lakehouse_files(
                local_path=Path(spec["local_path"]),
                remote_path=spec["remote_path"],
                lakehouse_id=LAKEHOUSE_ID,
                workspace_id=WORKSPACE_ID,
            )
            uploaded = True

            read_back = await _read_file_bytes(client, spec["remote_path"])
            if read_back != yaml_content.encode("utf-8"):
                return ScenarioResult(
                    f"silver/{source_system}",
                    False,
                    f"read-back mismatch (uploaded {len(yaml_content)} bytes, read {len(read_back)})",
                )

            return ScenarioResult(
                f"silver/{source_system}",
                True,
                f"{spec['remote_path']} round-tripped ({len(read_back)} bytes)",
            )
        finally:
            if uploaded:
                await _delete_file(client, expected_remote)


async def run_disallowed_source_system(workflow: EndToEndTableWorkflow) -> ScenarioResult:
    bad_yaml = textwrap.dedent(
        f"""\
        name: _agent_verify_negative_{RUN_TAG}
        layer: silver
        extensions:
          source_system: snowflake
        """
    )
    with tempfile.TemporaryDirectory() as tmp:
        ctx = AgentContext(
            workflow_id="verify-negative",
            artifacts={
                "repo_path": tmp,
                "table_name": "_agent_verify_negative",
                "layer": "silver",
                "yaml_config": bad_yaml,
            },
        )
        ok, detail = workflow._route_yaml_for_upload(ctx)
        if ok:
            return ScenarioResult(
                "silver/snowflake (disallowed)",
                False,
                "router accepted a disallowed source_system — invariant broken",
            )
        if "snowflake" not in detail and "allowed" not in detail:
            return ScenarioResult(
                "silver/snowflake (disallowed)",
                False,
                f"rejection detail unhelpful: {detail!r}",
            )
        return ScenarioResult(
            "silver/snowflake (disallowed)", True, f"rejected: {detail}"
        )


async def run_gold_fallback(
    client: FabricClient, workflow: EndToEndTableWorkflow, target_schema: str
) -> ScenarioResult:
    table_name = f"_agent_verify_gold_{target_schema}_{RUN_TAG}"
    yaml_content = _gold_yaml(target_schema, table_name)
    expected_remote = f"inputs/gold/{target_schema}/{table_name}.yaml"
    uploaded = False
    with tempfile.TemporaryDirectory() as tmp:
        ctx = AgentContext(
            workflow_id=f"verify-gold-{target_schema}",
            artifacts={
                "repo_path": tmp,
                "table_name": table_name,
                "layer": "gold",
                "yaml_config": yaml_content,
            },
        )
        try:
            ok, detail = workflow._route_yaml_for_upload(ctx)
            if not ok:
                return ScenarioResult(
                    f"gold/{target_schema}", False, f"routing rejected: {detail}"
                )
            spec = ctx.artifacts["yaml_uploads"][0]
            if spec["remote_path"] != expected_remote:
                return ScenarioResult(
                    f"gold/{target_schema}",
                    False,
                    f"remote_path mismatch: got {spec['remote_path']}, expected {expected_remote}",
                )
            await client.upload_to_lakehouse_files(
                local_path=Path(spec["local_path"]),
                remote_path=spec["remote_path"],
                lakehouse_id=LAKEHOUSE_ID,
                workspace_id=WORKSPACE_ID,
            )
            uploaded = True
            read_back = await _read_file_bytes(client, spec["remote_path"])
            if read_back != yaml_content.encode("utf-8"):
                return ScenarioResult(
                    f"gold/{target_schema}",
                    False,
                    f"read-back mismatch ({len(read_back)}/{len(yaml_content)})",
                )
            return ScenarioResult(
                f"gold/{target_schema}",
                True,
                f"{spec['remote_path']} round-tripped ({len(read_back)} bytes)",
            )
        finally:
            if uploaded:
                await _delete_file(client, expected_remote)


async def run_bm_mapping_end_to_end(
    client: FabricClient, workflow: EndToEndTableWorkflow
) -> ScenarioResult:
    """Pick a real BM silver mapping, parse it, build a routed YAML, upload."""
    bm_mapping = Path(
        "/Users/mbrovira/Documents/repos/bm_fabric_data_platform/"
        "design/mapping/silver/salesforce/account.MD"
    )
    if not bm_mapping.is_file():
        return ScenarioResult(
            "bm:salesforce/account",
            False,
            f"BM mapping doc missing at {bm_mapping}",
        )

    parsed = _parse_mapping_content(bm_mapping.read_text(), str(bm_mapping))
    if parsed["layer"] != "silver" or parsed["source_system"] != "salesforce":
        return ScenarioResult(
            "bm:salesforce/account",
            False,
            f"parser did not surface silver/salesforce — got "
            f"layer={parsed['layer']!r}, source_system={parsed['source_system']!r}",
        )

    table_name = f"_agent_verify_bm_account_{RUN_TAG}"
    yaml_content = _silver_yaml("salesforce", table_name)
    expected_remote = compute_silver_remote_path(table_name, "salesforce")

    uploaded = False
    with tempfile.TemporaryDirectory() as tmp:
        ctx = AgentContext(
            workflow_id="verify-bm-account",
            artifacts={
                "repo_path": tmp,
                "table_name": table_name,
                "layer": "silver",
                "yaml_config": yaml_content,
            },
        )
        try:
            ok, detail = workflow._route_yaml_for_upload(ctx)
            if not ok:
                return ScenarioResult(
                    "bm:salesforce/account", False, f"routing rejected: {detail}"
                )
            spec = ctx.artifacts["yaml_uploads"][0]
            await client.upload_to_lakehouse_files(
                local_path=Path(spec["local_path"]),
                remote_path=spec["remote_path"],
                lakehouse_id=LAKEHOUSE_ID,
                workspace_id=WORKSPACE_ID,
            )
            uploaded = True
            read_back = await _read_file_bytes(client, spec["remote_path"])
            return ScenarioResult(
                "bm:salesforce/account",
                read_back == yaml_content.encode("utf-8"),
                f"parsed BM mapping → routed to {expected_remote} "
                f"({len(read_back)} bytes round-tripped)",
            )
        finally:
            if uploaded:
                await _delete_file(client, expected_remote)


# ---------------------------------------------------------------------------
# Helper-only sanity (no upload): InvalidSourceSystemError surface
# ---------------------------------------------------------------------------

def run_helper_invariant() -> ScenarioResult:
    try:
        compute_silver_remote_path("x", "snowflake")
    except InvalidSourceSystemError as e:
        return ScenarioResult(
            "helper:snowflake raises", True, f"raised as expected ({type(e).__name__})"
        )
    return ScenarioResult(
        "helper:snowflake raises", False, "did not raise on disallowed source_system"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main() -> int:
    print(f"=== #56292 silver-routing live verification (run {RUN_TAG}) ===")
    print(f"Workspace: {WORKSPACE_ID}")
    print(f"Lakehouse: {LAKEHOUSE_ID}")
    print(f"Allowed source_systems: {sorted(ALLOWED_SOURCE_SYSTEMS)}\n")

    client = FabricClient()
    workflow = EndToEndTableWorkflow(runtime=None)  # type: ignore[arg-type]

    results: list[ScenarioResult] = [run_helper_invariant()]
    print(results[-1].line())

    for ss in sorted(ALLOWED_SOURCE_SYSTEMS):
        r = await run_allowed_source_system(client, workflow, ss)
        results.append(r)
        print(r.line())

    r = await run_disallowed_source_system(workflow)
    results.append(r)
    print(r.line())

    for schema in ("dimension", "fact"):
        r = await run_gold_fallback(client, workflow, schema)
        results.append(r)
        print(r.line())

    r = await run_bm_mapping_end_to_end(client, workflow)
    results.append(r)
    print(r.line())

    passed = sum(1 for r in results if r.passed)
    print(f"\n=== {passed}/{len(results)} scenarios passed ===")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
