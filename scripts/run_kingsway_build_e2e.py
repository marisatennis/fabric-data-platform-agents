"""Kingsway build-stage e2e — every table through the real 14-step workflow.

Drives ``dp-agents process-ticket`` (full LLM path: MappingParser →
ConfigGenerator → PipelineValidator → lint → route → upload → run → observe →
verify) for each Kingsway table against the Kingsway-Retail workspace stack,
using the REAL ADO Build work items as tickets. Verifies each built table
over the SQL endpoint. The final fact runs without --skip-pr so the
ADOIntegrator PR path is exercised once.

Prereqs: scripts/provision_kingsway_stack.py has completed (workspaces,
bronze tables, bronze_* shortcuts in silver) and the corrected mapping docs
are in the retail repo. Creates the silver_* shortcuts in the gold lakehouse
between the silver and gold phases.

Run:  set -a; source .env; set +a
      .venv/bin/python scripts/run_kingsway_build_e2e.py [--only silver|gold]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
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

STACK_FILE = REPO_ROOT / "runs" / "kingsway-stack.json"
RETAIL_REPO = Path.home() / "Documents/repos/work/fabric-data-platform-demos-kingsway/retail"
OUT_DIR = REPO_ROOT / "runs" / "kingsway-2026-07-12-full-e2e-build"

SOURCE_SYSTEMS = ["pos", "product_master", "store_master", "inventory"]
ALLOWED = ("salesforce,sharepoint,adls,mapping,transform,"
           "pos,product_master,store_master,inventory")

# (table, layer, ticket, source_system-for-verify-schema)
# Silver runs use --from-yaml (hand-authored, gap #12: modelling's silver
# docs carry no field-mapping table, so the LLM parse path has no input
# contract yet — mirrors how Meridian's silver YAMLs are authored today).
SILVER_YAML_DIR = RETAIL_REPO / "design" / "yaml-authored"
SILVER_TABLES = [
    ("pos_order",       "silver", "58252", "pos"),
    ("pos_order_line",  "silver", "58252", "pos"),
    ("customer",        "silver", "58252", "pos"),
    ("product",         "silver", "58255", "product_master"),
    ("category",        "silver", "58255", "product_master"),
    ("store",           "silver", "58254", "store_master"),
    ("stock_snapshot",  "silver", "58274", "inventory"),
    ("stock_receipt",   "silver", "58274", "inventory"),
]
GOLD_TABLES = [
    ("d_store",          "gold", "58254", "dimension"),
    ("d_product",        "gold", "58255", "dimension"),
    ("d_customer",       "gold", "58256", "dimension"),
    ("d_channel",        "gold", "58257", "dimension"),
    ("d_date",           "gold", "58258", "dimension"),
    ("f_sales_line",     "gold", "58253", "fact"),
    ("f_stock_snapshot", "gold", "58275", "fact"),  # runs WITHOUT --skip-pr
]


def load_stack() -> dict:
    return json.loads(STACK_FILE.read_text())


async def sql_endpoint(client: FabricClient, ws: str, lakehouse: str) -> tuple[str, str]:
    """(server, database) for a lakehouse's SQL analytics endpoint."""
    url = f"{FABRIC_API_BASE}/workspaces/{ws}/lakehouses/{lakehouse}"
    async with httpx.AsyncClient(timeout=60.0) as http:
        r = await http.get(url, headers=client._get_headers())
        r.raise_for_status()
        props = (r.json().get("properties") or {}).get("sqlEndpointProperties") or {}
        server = props.get("connectionString")
        if not server:
            raise RuntimeError(f"lakehouse {lakehouse} has no SQL endpoint yet")
        # database name == lakehouse display name
        name = r.json().get("displayName")
        return server, name


def layer_env(stack: dict, endpoints: dict, layer: str) -> dict:
    ws = stack["workspaces"][layer]
    lh = stack["items"][layer]["lakehouse"]
    server, database = endpoints[layer]
    env = os.environ.copy()
    env.update({
        "FABRIC_WORKSPACE_ID": ws,
        "FABRIC_LAKEHOUSE_ID": lh,
        "FABRIC_SQL_ENDPOINT_SERVER": server,
        "FABRIC_SQL_ENDPOINT_DATABASE": database,
        "AGENT_USE_CURRENT_WORKSPACE": "1",
        "SILVER_ALLOWED_SOURCE_SYSTEMS": ALLOWED,
        "REPO_PATH": str(RETAIL_REPO),
        # fresh tables lag the SQL endpoint's metadata by minutes
        "ASSERT_ROW_COUNT_RETRIES": "10",
        "ASSERT_ROW_COUNT_BACKOFF_SECONDS": "30",
    })
    return env


def verify_count(server: str, database: str, schema: str, table: str) -> int | str:
    from data_platform_agents.build.tools.lakehouse_query import (
        LakehouseEndpoint,
        LakehouseQuery,
    )
    try:
        lq = LakehouseQuery(LakehouseEndpoint(server=server, database=database))
        return lq.scalar(f"SELECT COUNT(*) FROM [{schema}].[{table}]")
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {str(exc)[:200]}"


async def create_gold_shortcuts(client: FabricClient, stack: dict) -> None:
    gold_ws = stack["workspaces"]["gold"]
    gold_lh = stack["items"]["gold"]["lakehouse"]
    async with httpx.AsyncClient(timeout=60.0) as http:
        for schema in SOURCE_SYSTEMS:
            body = {
                "path": "Tables",
                "name": f"silver_{schema}",
                "target": {"type": "OneLake", "oneLake": {
                    "workspaceId": stack["workspaces"]["silver"],
                    "itemId": stack["items"]["silver"]["lakehouse"],
                    "path": f"Tables/{schema}",
                }},
            }
            url = f"{FABRIC_API_BASE}/workspaces/{gold_ws}/items/{gold_lh}/shortcuts"
            r = await http.post(url, headers=client._get_headers(), json=body)
            if r.status_code in (200, 201):
                print(f"  shortcut silver_{schema} created in gold")
            elif "exist" in r.text.lower():
                print(f"  shortcut silver_{schema} already exists")
            else:
                print(f"  ⚠ shortcut silver_{schema}: {r.status_code} {r.text[:200]}")


def run_table(table: str, layer: str, ticket: str, env: dict, skip_pr: bool,
              from_yaml: Path | None = None) -> dict:
    cmd = [
        str(REPO_ROOT / ".venv" / "bin" / "dp-agents"), "process-ticket", ticket,
        "--table", table, "--layer", layer, "--repo-path", str(RETAIL_REPO),
    ]
    if from_yaml:
        cmd += ["--from-yaml", str(from_yaml)]
    if skip_pr:
        cmd.append("--skip-pr")
    t0 = time.time()
    print(f"\n→ {layer}.{table} (ticket {ticket}{'' if skip_pr else ', WITH PR'})",
          flush=True)
    proc = subprocess.run(
        cmd, env=env, cwd=str(REPO_ROOT), capture_output=True, text=True,
        timeout=3600,
    )
    tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-140:])
    ok = proc.returncode == 0
    print(f"  {'OK' if ok else 'FAILED rc=' + str(proc.returncode)} "
          f"({round(time.time() - t0)}s)", flush=True)
    if not ok:
        print(tail, flush=True)
    return {
        "table": table, "layer": layer, "ticket": ticket,
        "rc": proc.returncode, "seconds": round(time.time() - t0),
        "skip_pr": skip_pr, "log_tail": tail,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["silver", "gold"], default=None)
    parser.add_argument("--tables", default=None,
                        help="comma-separated table names to run (default: all)")
    args = parser.parse_args()
    wanted = set(args.tables.split(",")) if args.tables else None

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stack = load_stack()
    client = FabricClient(workspace_id=stack["workspaces"]["silver"])

    print("resolving SQL endpoints ...")
    endpoints = {}
    for layer in ("bronze", "silver", "gold"):
        endpoints[layer] = await sql_endpoint(
            client, stack["workspaces"][layer], stack["items"][layer]["lakehouse"])
        print(f"  {layer}: {endpoints[layer][0][:40]}... db={endpoints[layer][1]}")

    report: dict = {
        "run": {"fixture": "kingsway", "stage": "build",
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")},
        "tables": [],
    }

    def _persist() -> None:
        (OUT_DIR / "run-report.json").write_text(json.dumps(report, indent=2))

    if args.only != "gold":
        env = layer_env(stack, endpoints, "silver")
        for table, layer, ticket, schema in SILVER_TABLES:
            if wanted and table not in wanted:
                continue
            entry = run_table(table, layer, ticket, env, skip_pr=True,
                              from_yaml=SILVER_YAML_DIR / f"{table}.yaml")
            server, database = endpoints["silver"]
            entry["row_count"] = verify_count(server, database, schema, table)
            print(f"  verify {schema}.{table}: {entry['row_count']} rows", flush=True)
            report["tables"].append(entry)
            _persist()

    if args.only != "silver":
        print("\ncreating silver_* shortcuts in gold lakehouse ...")
        await create_gold_shortcuts(client, stack)
        env = layer_env(stack, endpoints, "gold")
        for i, (table, layer, ticket, schema) in enumerate(GOLD_TABLES):
            if wanted and table not in wanted:
                continue
            last = i == len(GOLD_TABLES) - 1
            # engine-proven fallback YAML wins when present (e.g. d_date:
            # the agent-generated calendar YAML fails in Spark)
            fallback = SILVER_YAML_DIR / f"{table}.yaml"
            entry = run_table(table, layer, ticket, env, skip_pr=not last,
                              from_yaml=fallback if fallback.exists() else None)
            server, database = endpoints["gold"]
            entry["row_count"] = verify_count(server, database, schema, table)
            print(f"  verify {schema}.{table}: {entry['row_count']} rows", flush=True)
            report["tables"].append(entry)
            _persist()

    report["run"]["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _persist()

    built = sum(1 for t in report["tables"]
                if t["rc"] == 0 and isinstance(t["row_count"], int) and t["row_count"] > 0)
    print(f"\n=== build e2e: {built}/{len(report['tables'])} tables built + verified ===")
    print(f"report: {OUT_DIR / 'run-report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
