"""End-to-end verification of #56292 against the Meridian asset-management stack.

What this proves (vs. the OneLake round-trip smoke test):
- The routing helper accepts Meridian's source_systems (crm, reference, targets).
- A routed YAML uploaded to the Meridian silver workspace's lakehouse Files/
  actually triggers a real silver-template notebook run.
- The notebook produces a Delta table under Tables/<source_system>/<name>/
  with non-empty data.
- Same flow for multiple distinct source_systems (multi-scenario).

What this still does NOT prove:
- LLM-driven YAML generation (Meridian has no design/mapping/silver/ docs,
  only the generated YAMLs; the MappingParser+ConfigGenerator path is left to
  a future scenario that targets a repo with mapping MDs).
- ADOIntegrator opening a PR (skipped here on purpose — verification runs
  must not open real PRs).

Workspace pool:
  bronze  Meridian-AssetMgmt-bronze       001a3c7f-093a-44a8-b752-e2aca0240fe1
  silver  Meridian-AssetMgmt-silver       d35260b4-5cda-44d3-b7a6-e8547b6b4634
  gold    Meridian-AssetMgmt-gold         03301adb-0492-4308-8f8f-01e82b1accea

Run:
    .venv/bin/python scripts/verify_workflow_e2e_meridian.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from data_platform_agents.core.base_agent import AgentContext  # noqa: E402
from data_platform_agents.build.tools.fabric_tools import (  # noqa: E402
    ONELAKE_API_BASE,
    FabricClient,
)
from data_platform_agents.build.workflows.end_to_end_table import (  # noqa: E402
    EndToEndTableWorkflow,
)

load_dotenv(REPO_ROOT / ".env")

MERIDIAN = {
    "bronze_ws_id": "001a3c7f-093a-44a8-b752-e2aca0240fe1",
    "silver_ws_id": "d35260b4-5cda-44d3-b7a6-e8547b6b4634",
    "gold_ws_id":   "03301adb-0492-4308-8f8f-01e82b1accea",
    "log_ws_id":    "8f640861-cb20-4c14-9a9a-eeebb56a0235",
    "reporting_ws_id": "2ad4b4c5-fb72-4147-bfce-a330ae41e108",
    "pool_id": "meridian-verify",
    "bypass": True,
}

MERIDIAN_REPO = Path(
    "/Users/mbrovira/Documents/repos/fabric-data-platform-demos/asset-management"
)

# Scenarios: (source_system, table_name) — pick small tables across different
# source_systems so we exercise the multi-scenario rule.
SCENARIOS: list[tuple[str, str]] = [
    ("crm", "user"),
    ("reference", "sector"),
    ("targets", "annual_targets"),
]


@dataclass
class ScenarioResult:
    label: str
    routed_remote: str | None
    uploaded: bool
    notebook_run_id: str | None
    notebook_status: str | None
    table_path: str | None
    table_files_count: int
    table_bytes: int
    detail: str
    passed: bool

    def line(self) -> str:
        mark = "PASS" if self.passed else "FAIL"
        return (
            f"  [{mark}] {self.label} — {self.detail}\n"
            f"         routed_remote={self.routed_remote}\n"
            f"         notebook={self.notebook_status} run={self.notebook_run_id}\n"
            f"         table={self.table_path} files={self.table_files_count} bytes={self.table_bytes}"
        )


# --------------------------------------------------------------------------- OneLake helpers

async def _storage_token(client: FabricClient) -> str:
    return client.credential.get_token("https://storage.azure.com/.default").token


async def _list_table_files(
    client: FabricClient, workspace_id: str, lakehouse_id: str, table_path: str
) -> tuple[int, int]:
    """Return (file_count, total_bytes) for Tables/<table_path>/ via OneLake DFS."""
    token = await _storage_token(client)
    base = f"{ONELAKE_API_BASE}/{workspace_id}/{lakehouse_id}"
    async with httpx.AsyncClient(timeout=60.0) as http:
        r = await http.get(
            base,
            headers={"Authorization": f"Bearer {token}"},
            params={
                "resource": "filesystem",
                "recursive": "true",
                "directory": f"Tables/{table_path}",
            },
        )
        if r.status_code == 404:
            return 0, 0
        r.raise_for_status()
        paths = r.json().get("paths", [])
        files = [p for p in paths if not p.get("isDirectory")]
        total = sum(int(p.get("contentLength", 0)) for p in files)
        return len(files), total


# --------------------------------------------------------------------------- scenario runner

async def run_scenario(
    source_system: str, table_name: str
) -> ScenarioResult:
    label = f"{source_system}/{table_name}"
    yaml_path = (
        MERIDIAN_REPO / "datalake" / "inputs" / "silver" / source_system / f"{table_name}.yaml"
    )
    if not yaml_path.is_file():
        return ScenarioResult(
            label=label,
            routed_remote=None,
            uploaded=False,
            notebook_run_id=None,
            notebook_status=None,
            table_path=None,
            table_files_count=0,
            table_bytes=0,
            detail=f"missing Meridian YAML at {yaml_path}",
            passed=False,
        )

    yaml_text = yaml_path.read_text()

    # Build a context with the YAML already produced (Meridian has no
    # mapping MDs to parse), the Meridian pool dict, and Meridian as repo.
    workflow = EndToEndTableWorkflow(runtime=None)  # type: ignore[arg-type]
    ctx = AgentContext(
        workflow_id=f"verify-meridian-{source_system}-{table_name}",
        ticket_id="0",
        artifacts={
            "repo_path": str(MERIDIAN_REPO),
            "table_name": table_name,
            "layer": "silver",
            "yaml_config": yaml_text,
            "workspace_pool": MERIDIAN,
        },
    )

    # Step 1: route the YAML (uses the config-driven allowed set, so Meridian
    # source_systems pass).
    ok, detail = workflow._route_yaml_for_upload(ctx)
    if not ok:
        return ScenarioResult(
            label=label,
            routed_remote=None,
            uploaded=False,
            notebook_run_id=None,
            notebook_status=None,
            table_path=None,
            table_files_count=0,
            table_bytes=0,
            detail=f"routing failed: {detail}",
            passed=False,
        )
    spec = ctx.artifacts["yaml_uploads"][0]
    remote_path = spec["remote_path"]
    local_path = Path(spec["local_path"])

    # Step 2: upload via FabricClient to the SILVER workspace's lakehouse.
    silver_ws = MERIDIAN["silver_ws_id"]
    silver_client = FabricClient(workspace_id=silver_ws)
    silver_lakehouses = await silver_client.list_items(
        workspace_id=silver_ws, item_type="Lakehouse"
    )
    silver_lh = next((it for it in silver_lakehouses if it.name == "silver"), None)
    if silver_lh is None:
        return ScenarioResult(
            label=label, routed_remote=remote_path, uploaded=False,
            notebook_run_id=None, notebook_status=None,
            table_path=None, table_files_count=0, table_bytes=0,
            detail="silver lakehouse not found",
            passed=False,
        )
    await silver_client.upload_to_lakehouse_files(
        local_path=local_path,
        remote_path=remote_path,
        lakehouse_id=silver_lh.id,
        workspace_id=silver_ws,
    )

    # Step 3: trigger silver-template scoped to our uploaded YAML via the
    # `run_files` parameter. The notebook reads the parameter and processes
    # only that file.
    notebooks = await silver_client.list_items(
        workspace_id=silver_ws, item_type="Notebook"
    )
    silver_template = next((it for it in notebooks if it.name == "silver-template"), None)
    if silver_template is None:
        return ScenarioResult(
            label=label, routed_remote=remote_path, uploaded=True,
            notebook_run_id=None, notebook_status=None,
            table_path=None, table_files_count=0, table_bytes=0,
            detail="silver-template notebook not found",
            passed=False,
        )
    # silver-template expects FILE_PATH at the lakehouse-mounted location,
    # FULL_LOAD/DEBUG/RUN_ID — matching what the Executor sends.
    file_path = f"/lakehouse/default/Files/{remote_path}"
    run_id_param = str(uuid.uuid4())
    run_result = await silver_client.execute_notebook(
        notebook_id=silver_template.id,
        parameters={
            "FILE_PATH": file_path,
            "FULL_LOAD": True,
            "DEBUG": False,
            "RUN_ID": run_id_param,
        },
        timeout_seconds=1800,
    )
    notebook_status = getattr(run_result.status, "value", str(run_result.status))
    run_id = getattr(run_result, "run_id", None)

    # Step 4: confirm the Delta table exists under Tables/<source_system>/<name>/
    table_subpath = f"{source_system}/{table_name}"
    await asyncio.sleep(2)  # small grace for DFS to publish
    files_count, total_bytes = await _list_table_files(
        silver_client, silver_ws, silver_lh.id, table_subpath
    )
    table_ok = files_count > 0 and total_bytes > 0

    # Fabric returns "Completed" (capital C) — compare case-insensitively.
    passed = (notebook_status or "").lower() == "completed" and table_ok
    detail = (
        f"routed → uploaded → silver-template {notebook_status} → "
        f"Tables/{table_subpath} has {files_count} files ({total_bytes} bytes)"
    )
    return ScenarioResult(
        label=label,
        routed_remote=remote_path,
        uploaded=True,
        notebook_run_id=run_id,
        notebook_status=notebook_status,
        table_path=f"Tables/{table_subpath}",
        table_files_count=files_count,
        table_bytes=total_bytes,
        detail=detail,
        passed=passed,
    )


# --------------------------------------------------------------------------- main

async def main() -> int:
    print("=== #56292 silver-routing E2E (Meridian asset-management) ===")
    print(f"  bronze : {MERIDIAN['bronze_ws_id']}")
    print(f"  silver : {MERIDIAN['silver_ws_id']}")
    print(f"  scenarios: {SCENARIOS}\n")

    results: list[ScenarioResult] = []
    for ss, name in SCENARIOS:
        t0 = time.monotonic()
        try:
            r = await run_scenario(ss, name)
        except Exception as e:
            r = ScenarioResult(
                label=f"{ss}/{name}",
                routed_remote=None, uploaded=False,
                notebook_run_id=None, notebook_status=None,
                table_path=None, table_files_count=0, table_bytes=0,
                detail=f"exception: {type(e).__name__}: {e}",
                passed=False,
            )
        elapsed = time.monotonic() - t0
        print(r.line())
        print(f"         elapsed: {elapsed:.1f}s\n")
        results.append(r)

    passed = sum(1 for r in results if r.passed)
    print(f"=== {passed}/{len(results)} scenarios passed ===")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
