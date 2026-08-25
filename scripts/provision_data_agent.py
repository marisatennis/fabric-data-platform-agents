"""Provision a cross-layer Fabric data agent via RAW REST (#59008 DA4).

No notebook, no .NET, no SDK. The official ``fabric-data-agent-sdk`` drags in
sempy (needs the .NET runtime, built for Fabric notebooks). The data-agent
management surface is a plain Fabric REST API — this drives it directly with
httpx + an ``az login`` bearer token, exactly like the runtime MCP query client.
Reverse-engineered from the SDK's own REST calls.

Flow (all against ``api.fabric.microsoft.com``):
  1. POST  /v1/workspaces/{host}/dataagents        create the item (LLMPlugin)
  2. PATCH .../dataAgents/{id}/staging/settings     aiInstructions
  3. POST  .../staging/datasources    (per layer)   ground on each lakehouse
     — each is a long-running op; add sequentially, wait for it to appear
  4. select leaf TABLE elements (default is unselected — selecting the root
     "Schemas" node does NOT cascade; without this every query fails)
  5. POST  .../staging/publish                       publish

CONFIG COMES FROM THE ENVIRONMENT — no ids are hardcoded (so this file carries
NO tenant identifiers and is safe to commit / mirror). Set them in a gitignored
``.env.dataagent`` (see ``.env.dataagent.example``) and either export them or let
this script load that file. Required:

    DA_AGENT_WORKSPACE            workspace that HOSTS the agent
    DA_<LAYER>_WORKSPACE          e.g. DA_BRONZE_WORKSPACE / DA_SILVER_... / DA_GOLD_...
    DA_<LAYER>_LAKEHOUSE          the lakehouse item id in that workspace
    DA_AGENT_NAME   (optional)    default "Cross-layer Acceptance Agent"
    DA_INSTRUCTIONS (optional)    the aiInstructions text

Any subset of BRONZE/SILVER/GOLD layers may be configured; layers with both a
workspace and a lakehouse set are grounded.

Run with the normal repo venv (httpx + azure-identity — NO 3.12/.NET needed):
    python scripts/provision_data_agent.py

VERIFIED WORKING (2026-07-28) on the Kingsway stack: after selecting the leaf
TABLE elements the agent answered the gold layer 3/3 vs ground truth (d_store 11,
d_product 60, f_sales_line 645). Answers are non-deterministic — a query may
transiently fail and succeed on retry, so the acceptance harness is advisory.
"""

from __future__ import annotations

import os
import sys
import time

import httpx

BASE = "https://api.fabric.microsoft.com"
LAYER_NAMES = ("BRONZE", "SILVER", "GOLD")


def _load_env_file(path: str = ".env.dataagent") -> None:
    """Best-effort load of KEY=VALUE lines from a gitignored env file."""
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _config() -> tuple[str, str, str, list[tuple[str, str, str]]]:
    _load_env_file()
    host = os.environ.get("DA_AGENT_WORKSPACE")
    if not host:
        sys.exit("DA_AGENT_WORKSPACE not set — see scripts/.env.dataagent.example")
    name = os.environ.get("DA_AGENT_NAME", "Cross-layer Acceptance Agent")
    instructions = os.environ.get(
        "DA_INSTRUCTIONS",
        "Answer factual questions about the data platform across its bronze, "
        "silver and gold layers. For a count or metric, return only the single "
        "numeric value.")
    layers = []
    for layer in LAYER_NAMES:
        ws = os.environ.get(f"DA_{layer}_WORKSPACE")
        lh = os.environ.get(f"DA_{layer}_LAKEHOUSE")
        if ws and lh:
            layers.append((layer.lower(), ws, lh))
    if not layers:
        sys.exit("no layers configured — set DA_<LAYER>_WORKSPACE / _LAKEHOUSE")
    return host, name, instructions, layers


def _token() -> str:
    from azure.identity import AzureCliCredential

    return AzureCliCredential().get_token("https://api.fabric.microsoft.com/.default").token


def main() -> int:
    host, name, instructions, layers = _config()
    c = httpx.Client(base_url=BASE, timeout=120, headers={
        "Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})

    # 1. create (idempotent: 409 already-exists -> look it up)
    r = c.post(f"/v1/workspaces/{host}/dataagents",
               json={"artifactType": "LLMPlugin", "displayName": name})
    if r.status_code in (200, 201, 202):
        agent_id = r.json().get("id")
    elif r.status_code == 409:
        agents = c.get(f"/v1/workspaces/{host}/dataAgents").json().get("value", [])
        agent_id = next((a["id"] for a in agents if a.get("displayName") == name), None)
    else:
        sys.exit(f"create failed: {r.status_code} {r.text[:200]}")
    if not agent_id:
        sys.exit("could not resolve agent id")
    b = f"/v1/workspaces/{host}/dataAgents/{agent_id}"
    print(f"agent: {name} -> {agent_id}")

    # 2. instructions
    c.patch(f"{b}/staging/settings", json={"aiInstructions": instructions})

    # 3. datasources — sequential (each is a long-running op; back-to-back 409s)
    def lake_ids() -> set[str]:
        return {d.get("lakehouseReference", {}).get("itemId")
                for d in c.get(f"{b}/staging/datasources").json().get("value", [])}

    for label, ws, lake in layers:
        if lake in lake_ids():
            print(f"  {label}: present")
            continue
        for _ in range(8):
            r = c.post(f"{b}/staging/datasources", json={
                "type": "LakehouseTables",
                "lakehouseReference": {"referenceType": "ById",
                                       "itemId": lake, "workspaceId": ws}})
            if r.status_code in (200, 201, 202):
                break
            if r.status_code == 409:
                time.sleep(6)
                continue
            print(f"  {label}: {r.status_code} {r.text[:120]}", file=sys.stderr)
            break
        for _ in range(10):
            if lake in lake_ids():
                print(f"  {label}: grounded")
                break
            time.sleep(5)

    # 4. select every leaf TABLE element (selecting the root does NOT cascade)
    def select_tables(ds_id: str, root_id: str | None = None, depth: int = 0) -> int:
        params = {"rootId": root_id} if root_id else {}
        elems = c.get(f"{b}/staging/datasources/{ds_id}/elements",
                      params=params).json().get("value", [])
        n = 0
        for e in elems:
            if e.get("type") == "Table":
                c.patch(f"{b}/staging/datasources/{ds_id}/elements",
                        params={"id": e["id"]}, json={"isSelected": True})
                n += 1
            elif depth < 4 and e.get("type") in ("Schemas", "Schema", "Tables"):
                n += select_tables(ds_id, e["id"], depth + 1)
        return n

    for d in c.get(f"{b}/staging/datasources").json().get("value", []):
        print(f"  {d.get('displayName')}: selected {select_tables(d['id'])} tables")

    # 5. publish
    r = c.post(f"{b}/staging/publish",
               json={"publishedDescription": f"{name} (cross-layer acceptance)"})
    print(f"publish: {r.status_code}")
    print(f"\nMCP endpoint: {BASE}/v1/mcp/workspaces/{host}/dataagents/{agent_id}/agent")
    print(f"DA5: run the acceptance harness with workspace={host} agent={agent_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
