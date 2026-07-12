"""Provision the Kingsway-Retail Fabric stack for the agents e2e eval.

Follows fabric-data-platform-demos/asset-management/docs/DEPLOYMENT_RUNBOOK.md,
pointed at the retail/ engagement scaffold on branch test/kingsway-retail-e2e:

  1. create Kingsway-Retail-{bronze,silver,gold,log} workspaces on the capacity
  2. git-connect each workspace to retail/platform/<layer> + updateFromGit
  3. upload retail/datalake (libs + inputs, landing → bronze) to lakehouse Files/
  4. publish silver-env + gold-env
  5. run bronze-ingestion (real platform bronze path over the fixture CSVs)
  6. create bronze_* schema shortcuts in the silver lakehouse
  7. print the layer env blocks for .env.kingsway-{bronze,silver,gold}

Idempotent-ish: skips workspaces/items that already exist, so it can be
re-run after a partial failure.

Run:  set -a; source .env; set +a
      .venv/bin/python scripts/provision_kingsway_stack.py [--skip-envs]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

load_dotenv(REPO_ROOT / ".env")

from data_platform_agents.build.tools.fabric_tools import (  # noqa: E402
    FABRIC_API_BASE,
    FabricClient,
)

CAPACITY_ID = "d3fd30ac-77f0-4a6e-a5c4-0fbcf6cc1bca"  # same capacity as the Meridian pool
DEMOS_DIR = Path.home() / "Documents/repos/work/fabric-data-platform-demos-kingsway"
RETAIL = DEMOS_DIR / "retail"

GIT = {
    "organizationName": "KPMG-UK",
    "projectName": "tech-n-data",
    "gitProviderType": "AzureDevOps",
    "repositoryName": "fabric-data-platform-demos",
    "branchName": "test/kingsway-retail-e2e",
}

LAYERS = ["bronze", "silver", "gold", "log"]
WS_PREFIX = "Kingsway-Retail"
SOURCE_SYSTEMS = ["pos", "product_master", "store_master", "inventory"]
# log workspace's lakehouse is named "observability" in the platform tree
LAKEHOUSE_NAME = {"bronze": "bronze", "silver": "silver", "gold": "gold", "log": "observability"}


def _headers(client: FabricClient) -> dict:
    return client._get_headers()


async def _post(http, url, headers, body, ok=(200, 201, 202)) -> httpx.Response:
    r = await http.post(url, headers=headers, json=body)
    if r.status_code not in ok:
        raise RuntimeError(f"POST {url} -> {r.status_code}: {r.text[:500]}")
    return r


async def _wait_lro(http, response, headers, label, timeout=900) -> dict:
    if response.status_code != 202:
        return response.json() if response.text else {}
    loc = response.headers.get("Location")
    deadline = time.time() + timeout
    while time.time() < deadline:
        await asyncio.sleep(5)
        r = await http.get(loc, headers=headers)
        body = r.json() if r.text else {}
        status = body.get("status")
        if status == "Succeeded":
            # result may live behind the Location's /result endpoint
            return body
        if status == "Failed":
            raise RuntimeError(f"{label} LRO failed: {json.dumps(body)[:500]}")
    raise TimeoutError(f"{label} LRO timed out")


async def ensure_workspaces(client: FabricClient) -> dict[str, str]:
    ws_ids: dict[str, str] = {}
    existing = {w.name: w.id for w in await client.list_workspaces()}
    for layer in LAYERS:
        name = f"{WS_PREFIX}-{layer}"
        if name in existing:
            ws_ids[layer] = existing[name]
            print(f"  workspace {name} exists: {existing[name]}")
            continue
        ws = await client.create_workspace(
            name,
            CAPACITY_ID,
            description="Kingsway retail agents e2e TEST stack — safe to delete",
        )
        ws_ids[layer] = ws.id
        print(f"  workspace {name} created: {ws.id}")
    return ws_ids


async def git_connect(client: FabricClient, ws_ids: dict[str, str]) -> None:
    headers = _headers(client)
    async with httpx.AsyncClient(timeout=120.0) as http:
        for layer in LAYERS:
            ws = ws_ids[layer]
            base = f"{FABRIC_API_BASE}/workspaces/{ws}/git"
            # already connected?
            r = await http.get(f"{base}/connection", headers=headers)
            state = r.json() if r.text else {}
            if state.get("gitConnectionState") == "ConnectedAndInitialized":
                print(f"  {layer}: git already connected")
                continue
            details = {**GIT, "directoryName": f"retail/platform/{layer}"}
            if state.get("gitConnectionState") in (None, "NotConnected"):
                await _post(http, f"{base}/connect", headers,
                            {"gitProviderDetails": details})
                print(f"  {layer}: git connected")
            r = await _post(http, f"{base}/initializeConnection", headers,
                            {"initializationStrategy": "PreferRemote"})
            init = await _wait_lro(http, r, headers, f"{layer} git init")
            remote = init.get("remoteCommitHash") or (r.json() or {}).get("remoteCommitHash")
            if not remote:
                # fetch status for the hash
                rs = await http.get(f"{base}/status", headers=headers)
                remote = rs.json().get("remoteCommitHash")
            body = {
                "remoteCommitHash": remote,
                "conflictResolution": {
                    "conflictResolutionType": "Workspace",
                    "conflictResolutionPolicy": "PreferRemote",
                },
                "options": {"allowOverrideItems": True},
            }
            r = await _post(http, f"{base}/updateFromGit", headers, body)
            await _wait_lro(http, r, headers, f"{layer} updateFromGit")
            print(f"  {layer}: synced from git @ {remote[:10]}")


async def discover_items(client: FabricClient, ws_ids: dict[str, str]) -> dict:
    out: dict = {}
    for layer in LAYERS:
        items = await client.list_items(workspace_id=ws_ids[layer])
        out[layer] = {
            "lakehouse": next((i.id for i in items if i.type == "Lakehouse"), None),
            "sqlendpoint": next((i.id for i in items if i.type == "SQLEndpoint"), None),
            "notebooks": {i.name: i.id for i in items if i.type == "Notebook"},
            "environment": next((i.id for i in items if i.type == "Environment"), None),
        }
        print(f"  {layer}: {json.dumps({k: v for k, v in out[layer].items() if k != 'notebooks'})} "
              f"notebooks={list(out[layer]['notebooks'])}")
    return out


async def upload_datalake(client: FabricClient, ws_ids: dict, items: dict) -> None:
    jobs: list[tuple[str, Path, str]] = []  # (layer, local, remote)
    for layer in ("bronze", "silver", "gold"):
        for sub in ("libs", "inputs"):
            root = RETAIL / "datalake" / sub
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    jobs.append((layer, p, f"{sub}/{p.relative_to(root)}"))
    landing = RETAIL / "datalake" / "landing"
    for p in sorted(landing.rglob("*")):
        if p.is_file():
            jobs.append(("bronze", p, f"landing/{p.relative_to(landing)}"))

    sem = asyncio.Semaphore(8)

    async def _up(layer: str, local: Path, remote: str) -> None:
        async with sem:
            await client.upload_to_lakehouse_files(
                local_path=local,
                remote_path=remote,
                lakehouse_id=items[layer]["lakehouse"],
                workspace_id=ws_ids[layer],
            )

    await asyncio.gather(*(_up(*j) for j in jobs))
    print(f"  uploaded {len(jobs)} files across bronze/silver/gold Files/")


async def publish_envs(client: FabricClient, ws_ids: dict, items: dict) -> None:
    headers = _headers(client)
    async with httpx.AsyncClient(timeout=120.0) as http:
        pending = []
        for layer in ("silver", "gold"):
            env_id = items[layer]["environment"]
            if not env_id:
                print(f"  {layer}: no environment item — skipping publish")
                continue
            url = (f"{FABRIC_API_BASE}/workspaces/{ws_ids[layer]}/environments/"
                   f"{env_id}/staging/publish")
            await _post(http, url, headers, {})
            pending.append((layer, ws_ids[layer], env_id))
            print(f"  {layer}-env publish started")
        deadline = time.time() + 1800
        while pending and time.time() < deadline:
            await asyncio.sleep(30)
            still = []
            for layer, ws, env_id in pending:
                r = await http.get(
                    f"{FABRIC_API_BASE}/workspaces/{ws}/environments/{env_id}",
                    headers=headers,
                )
                state = (((r.json().get("properties") or {}).get("publishDetails") or {})
                         .get("state", "?"))
                if str(state).lower() == "success":
                    print(f"  {layer}-env published")
                elif str(state).lower() in ("failed", "cancelled"):
                    raise RuntimeError(f"{layer}-env publish {state}")
                else:
                    still.append((layer, ws, env_id))
            pending = still
        if pending:
            raise TimeoutError(f"env publish timed out for {[p[0] for p in pending]}")


async def run_notebook_with_config(
    client: FabricClient, ws_id: str, notebook_id: str,
    default_lakehouse: str | None, lakehouse_ws: str | None,
    environment_id: str | None = None, timeout: int = 2400,
) -> str:
    """Run a notebook job with executionData.configuration (lakehouse/env binding)."""
    headers = _headers(client)
    config: dict = {}
    if default_lakehouse:
        config["defaultLakehouse"] = {"name": None, "id": default_lakehouse,
                                      "workspaceId": lakehouse_ws}
        config["defaultLakehouse"] = {k: v for k, v in config["defaultLakehouse"].items()
                                      if v is not None}
    if environment_id:
        config["environment"] = {"id": environment_id, "workspaceId": ws_id}
    payload = {"executionData": {"configuration": config}} if config else {"executionData": {}}
    url = (f"{FABRIC_API_BASE}/workspaces/{ws_id}/items/{notebook_id}"
           f"/jobs/instances?jobType=RunNotebook")
    async with httpx.AsyncClient(timeout=120.0) as http:
        r = await _post(http, url, headers, payload)
        # poll the job instance
        loc = r.headers.get("Location")
        deadline = time.time() + timeout
        while time.time() < deadline:
            await asyncio.sleep(15)
            s = await http.get(loc, headers=headers)
            body = s.json() if s.text else {}
            status = body.get("status")
            if status in ("Completed", "Failed", "Cancelled", "Deduped"):
                if status != "Completed":
                    raise RuntimeError(
                        f"notebook job {status}: {json.dumps(body.get('failureReason'))[:400]}")
                return status
        raise TimeoutError("notebook job timed out")


async def create_shortcuts(client: FabricClient, ws_ids: dict, items: dict) -> None:
    """bronze_<schema> shortcuts in the silver lakehouse → bronze Tables/<schema>."""
    headers = _headers(client)
    silver_ws, silver_lh = ws_ids["silver"], items["silver"]["lakehouse"]
    async with httpx.AsyncClient(timeout=60.0) as http:
        for schema in SOURCE_SYSTEMS:
            body = {
                "path": "Tables",
                "name": f"bronze_{schema}",
                "target": {
                    "type": "OneLake",
                    "oneLake": {
                        "workspaceId": ws_ids["bronze"],
                        "itemId": items["bronze"]["lakehouse"],
                        "path": f"Tables/{schema}",
                    },
                },
            }
            url = (f"{FABRIC_API_BASE}/workspaces/{silver_ws}/items/"
                   f"{silver_lh}/shortcuts")
            r = await http.post(url, headers=headers, json=body)
            if r.status_code in (200, 201):
                print(f"  shortcut bronze_{schema} created")
            elif r.status_code == 400 and "exist" in r.text.lower():
                print(f"  shortcut bronze_{schema} already exists")
            else:
                raise RuntimeError(f"shortcut bronze_{schema}: {r.status_code} {r.text[:300]}")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-envs", action="store_true")
    parser.add_argument("--skip-bronze-run", action="store_true")
    args = parser.parse_args()

    client = FabricClient(workspace_id="00000000-0000-0000-0000-000000000000")

    print("1) workspaces", flush=True)
    ws_ids = await ensure_workspaces(client)

    print("2) git connect + sync", flush=True)
    await git_connect(client, ws_ids)

    print("3) discover items", flush=True)
    items = await discover_items(client, ws_ids)

    print("4) upload datalake files", flush=True)
    await upload_datalake(client, ws_ids, items)

    if not args.skip_envs:
        print("5) publish environments (silver/gold, ~10-15 min)", flush=True)
        await publish_envs(client, ws_ids, items)

    if not args.skip_bronze_run:
        print("6) run bronze-ingestion", flush=True)
        nb = items["bronze"]["notebooks"].get("bronze-ingestion")
        status = await run_notebook_with_config(
            client, ws_ids["bronze"], nb,
            items["bronze"]["lakehouse"], ws_ids["bronze"],
        )
        print(f"  bronze-ingestion: {status}")

    print("7) shortcuts bronze_* → silver lakehouse", flush=True)
    await create_shortcuts(client, ws_ids, items)

    print("\n=== stack ready — layer env blocks ===")
    state = {"workspaces": ws_ids, "items": items}
    (REPO_ROOT / "runs" / "kingsway-stack.json").write_text(json.dumps(state, indent=2))
    for layer in LAYERS:
        print(f"[{layer}] workspace={ws_ids[layer]} lakehouse={items[layer]['lakehouse']}")
    print("state written to runs/kingsway-stack.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
