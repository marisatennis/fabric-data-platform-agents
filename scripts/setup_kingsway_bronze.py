"""One-off scaffolding: land Kingsway fixture CSVs as bronze_* Delta tables.

Bronze ingestion is not one of the 14 agent workflow steps (the workflow
starts at silver/gold), so this script plays the role the platform's bronze
layer would: upload the fixture CSVs to the silver lakehouse Files/ area,
create a loader notebook, run it once to produce
``bronze_<source_system>.<table>`` Delta tables (empty string → NULL, types
per the load manifest), then verify row counts over the SQL endpoint.

Targets the Meridian-AssetMgmt-silver workspace (the provisioned agent-pool
silver workspace) — Kingsway tables are namespaced by their own
source_systems so nothing collides with the asset-management demo.

Run:  set -a; source .env; source .env.silver; set +a
      .venv/bin/python scripts/setup_kingsway_bronze.py
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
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
from data_platform_agents.build.tools.lakehouse_query import LakehouseQuery  # noqa: E402

SILVER_WS = "d35260b4-5cda-44d3-b7a6-e8547b6b4634"
SILVER_LH = "6fc36d12-e704-41f6-ad12-bc80568f78ea"
SOURCE_DATA = REPO_ROOT / "examples" / "engagements" / "kingsway" / "source-data"

TABLES: list[tuple[str, str]] = [
    ("pos", "customers"),
    ("pos", "orders"),
    ("pos", "order_lines"),
    ("product_master", "products"),
    ("product_master", "categories"),
    ("store_master", "stores"),
    ("inventory", "stock_daily"),
    ("inventory", "stock_receipts"),
]

NOTEBOOK_NAME = "kingsway-bronze-load"

LOADER_SOURCE = '''
# Kingsway bronze loader — fixture CSVs -> bronze_<source_system>.<table>
from pyspark.sql import functions as F

tables = {tables!r}

for source_system, table in tables:
    path = f"Files/landing/kingsway/{{source_system}}/{{table}}.csv"
    df = (spark.read.option("header", True).option("inferSchema", True)
          .option("nullValue", "").csv(path))
    target = f"bronze_{{source_system}}.{{table}}"
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS bronze_{{source_system}}")
    df.write.mode("overwrite").format("delta").saveAsTable(target)
    print(f"loaded {{target}}: {{df.count()}} rows")
'''


def notebook_ipynb(source: str) -> dict:
    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"language_info": {"name": "python"}},
        "cells": [
            {
                "cell_type": "code",
                "metadata": {},
                "source": source.splitlines(keepends=True),
                "outputs": [],
                "execution_count": None,
            }
        ],
    }


async def ensure_notebook(client: FabricClient) -> str:
    existing = await client.get_item_by_name(NOTEBOOK_NAME, "Notebook", SILVER_WS)
    payload_b64 = base64.b64encode(
        json.dumps(notebook_ipynb(LOADER_SOURCE.format(tables=TABLES))).encode()
    ).decode()
    definition = {
        "format": "ipynb",
        "parts": [
            {
                "path": "notebook-content.ipynb",
                "payload": payload_b64,
                "payloadType": "InlineBase64",
            }
        ],
    }
    headers = client._get_headers()
    async with httpx.AsyncClient(timeout=120.0) as http:
        if existing:
            url = (
                f"{FABRIC_API_BASE}/workspaces/{SILVER_WS}/notebooks/"
                f"{existing.id}/updateDefinition"
            )
            r = await http.post(url, headers=headers, json={"definition": definition})
            if r.status_code == 202:
                await _wait_lro(http, r, headers)
            else:
                r.raise_for_status()
            return existing.id
        url = f"{FABRIC_API_BASE}/workspaces/{SILVER_WS}/notebooks"
        r = await http.post(
            url,
            headers=headers,
            json={"displayName": NOTEBOOK_NAME, "definition": definition},
        )
        if r.status_code == 202:
            await _wait_lro(http, r, headers)
            item = await client.get_item_by_name(NOTEBOOK_NAME, "Notebook", SILVER_WS)
            return item.id
        r.raise_for_status()
        return r.json()["id"]


async def _wait_lro(http: httpx.AsyncClient, response: httpx.Response, headers) -> None:
    loc = response.headers.get("Location")
    for _ in range(60):
        await asyncio.sleep(3)
        r = await http.get(loc, headers=headers)
        body = r.json() if r.text else {}
        if body.get("status") in ("Succeeded", "Failed"):
            if body["status"] == "Failed":
                raise RuntimeError(f"LRO failed: {body}")
            return
    raise TimeoutError("Fabric LRO did not finish")


async def main() -> int:
    client = FabricClient(workspace_id=SILVER_WS)

    print("uploading fixture CSVs to Files/landing/kingsway/ ...", flush=True)
    for source_system, table in TABLES:
        local = SOURCE_DATA / source_system / f"{table}.csv"
        remote = f"landing/kingsway/{source_system}/{table}.csv"
        await client.upload_to_lakehouse_files(
            local_path=local,
            remote_path=remote,
            lakehouse_id=SILVER_LH,
            workspace_id=SILVER_WS,
        )
        print(f"  {local.name} -> Files/{remote}", flush=True)

    print("creating/updating loader notebook ...", flush=True)
    nb_id = await ensure_notebook(client)
    print(f"  notebook id {nb_id}", flush=True)

    print("running loader notebook ...", flush=True)
    result = await client.execute_notebook(
        notebook_id=nb_id, parameters=None, timeout_seconds=1800
    )
    status = getattr(result.status, "value", str(result.status))
    print(f"  run status: {status}", flush=True)
    if status.lower() != "completed":
        return 1

    print("verifying over the SQL endpoint ...", flush=True)
    lq = LakehouseQuery()
    ok = True
    for source_system, table in TABLES:
        try:
            n = lq.get_row_count(f"bronze_{source_system}", table)
        except Exception as exc:  # noqa: BLE001
            n, ok = f"ERROR {exc}", False
        print(f"  bronze_{source_system}.{table}: {n}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
