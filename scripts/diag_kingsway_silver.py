"""Diagnose the silver-template failure in the Kingsway silver workspace.

Creates/updates a `_diag-kingsway` notebook that replays the template's
phases under try/except — lib bootstrap, YAML read, defaults load, source
read, engine plan/run — and writes the first traceback to
Files/diag/last-error.txt. Then runs it bound to the silver lakehouse and
prints that file.

Run:  set -a; source .env; set +a
      .venv/bin/python scripts/diag_kingsway_silver.py
"""

from __future__ import annotations

import asyncio
import base64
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
    ONELAKE_API_BASE,
    FabricClient,
)

STACK = json.loads((REPO_ROOT / "runs" / "kingsway-stack.json").read_text())
WS = STACK["workspaces"]["silver"]
LH = STACK["items"]["silver"]["lakehouse"]

DIAG_SOURCE = r'''
import os, sys, traceback, zipfile

OUT = "/lakehouse/default/Files/diag"
os.makedirs(OUT, exist_ok=True)
err_path = f"{OUT}/last-error.txt"
log = []

def phase(name, fn):
    log.append(f"--- {name} ---")
    try:
        result = fn()
        log.append(f"{name}: OK {result if result is not None else ''}")
        return result
    except Exception:
        log.append(f"{name}: FAILED")
        log.append(traceback.format_exc())
        with open(err_path, "w") as fh:
            fh.write("\n".join(log))
        raise SystemExit(0)  # exit cleanly so we can read the file

LAKEHOUSE_ROOT = "/lakehouse/default/Files"
LIBS = f"{LAKEHOUSE_ROOT}/libs"

phase("libs_present", lambda: sorted(os.listdir(LIBS)))

def bootstrap():
    for sub in ("", "fabric_libs", "deltagen"):
        p = os.path.join(LIBS, sub)
        assert os.path.isdir(p), f"missing {p}"
    sys.path.insert(0, LIBS)
    import deltagen, fabric_libs  # noqa
    return f"deltagen from {deltagen.__file__}"
phase("bootstrap_engine", bootstrap)

FILE_PATH = f"{LAKEHOUSE_ROOT}/inputs/silver/pos/pos_order.yaml"
phase("yaml_exists", lambda: os.path.getsize(FILE_PATH))

DEFAULTS_PATH = f"{LAKEHOUSE_ROOT}/inputs/config/silver_defaults.yaml"

def load_cfg():
    from deltagen.model import TableConfig
    from deltagen.providers import YamlConfigProvider
    from deltagen.providers.macros import load_defaults
    load_defaults(DEFAULTS_PATH)
    provider = YamlConfigProvider(TableConfig, defaults_path=DEFAULTS_PATH)
    cfg = provider.load(FILE_PATH)
    return f"table={cfg.name} stages={[s.name for s in cfg.stages]}"
phase("load_config", load_cfg)

phase("read_source", lambda: spark.sql(
    "SELECT COUNT(*) c FROM silver.bronze_pos.orders").collect()[0].c)

def run_engine():
    # exactly the template's invocation path
    import uuid
    from deltagen.model import TableConfig
    from deltagen.providers import YamlConfigProvider
    from deltagen.providers.macros import load_defaults
    from deltagen.runner import PlanBuilder
    from deltagen.runner.writer import DeltaWriter, drop_temporary_columns
    from deltagen.fabric import create_fabric_context

    defaults = load_defaults(DEFAULTS_PATH)
    provider = YamlConfigProvider(TableConfig, defaults_path=DEFAULTS_PATH)
    config = provider.load(FILE_PATH)
    table_name = f"{config.layer}_{config.name}" if config.layer else config.name
    metrics_config = defaults.get("metrics", {})
    ctx = create_fabric_context(
        spark=spark, table_name=table_name, config=config,
        load_id=str(uuid.uuid4()),
        schema=metrics_config.get("schema", "log"),
        prefix=metrics_config.get("prefix", "deltagen"),
        environment=defaults.get("environment", "fabric"),
        auto_persist=metrics_config.get("auto_persist", True),
        log_summary=metrics_config.get("log_summary", True),
        full_load=True,
    )
    builder = PlanBuilder(config)
    df = builder.build(spark, debug=True, context=ctx)
    n = df.count()
    clean_df = drop_temporary_columns(df, config)
    target_table = (f"{config.target_schema}.{config.name}"
                    if config.target_schema else config.name)
    clean_df.write.format("delta").mode("overwrite").option(
        "overwriteSchema", "true").saveAsTable(target_table)
    ctx.metrics.complete()
    return f"{target_table}: {n} rows written"
phase("run_engine", run_engine)

with open(err_path, "w") as fh:
    fh.write("\n".join(log) + "\nALL PHASES OK")
print("\n".join(log))
'''


def ipynb(source: str) -> dict:
    return {"nbformat": 4, "nbformat_minor": 5,
            "metadata": {"language_info": {"name": "python"}},
            "cells": [{"cell_type": "code", "metadata": {},
                       "source": source.splitlines(keepends=True),
                       "outputs": [], "execution_count": None}]}


async def wait_lro(http, r, headers, timeout=300):
    if r.status_code != 202:
        return r.json() if r.text else {}
    loc = r.headers.get("Location")
    dl = time.time() + timeout
    while time.time() < dl:
        await asyncio.sleep(4)
        s = await http.get(loc, headers=headers)
        b = s.json() if s.text else {}
        if b.get("status") in ("Succeeded", "Failed"):
            if b["status"] == "Failed":
                raise RuntimeError(json.dumps(b)[:400])
            return b
    raise TimeoutError("lro")


async def main() -> int:
    client = FabricClient(workspace_id=WS)
    headers = client._get_headers()
    payload = base64.b64encode(json.dumps(ipynb(DIAG_SOURCE)).encode()).decode()
    definition = {"format": "ipynb", "parts": [
        {"path": "notebook-content.ipynb", "payload": payload,
         "payloadType": "InlineBase64"}]}

    async with httpx.AsyncClient(timeout=120.0) as http:
        existing = await client.get_item_by_name("_diag-kingsway", "Notebook", WS)
        if existing:
            r = await http.post(
                f"{FABRIC_API_BASE}/workspaces/{WS}/notebooks/{existing.id}/updateDefinition",
                headers=headers, json={"definition": definition})
            await wait_lro(http, r, headers)
            nb_id = existing.id
        else:
            r = await http.post(f"{FABRIC_API_BASE}/workspaces/{WS}/notebooks",
                                headers=headers,
                                json={"displayName": "_diag-kingsway",
                                      "definition": definition})
            await wait_lro(http, r, headers)
            item = await client.get_item_by_name("_diag-kingsway", "Notebook", WS)
            nb_id = item.id
        print(f"diag notebook: {nb_id}")

        body = {"executionData": {"configuration": {
            "defaultLakehouse": {"name": "silver", "id": LH, "workspaceId": WS},
            "environment": {"id": STACK["items"]["silver"]["environment"],
                            "workspaceId": WS},
        }}}
        r = await http.post(
            f"{FABRIC_API_BASE}/workspaces/{WS}/items/{nb_id}/jobs/instances?jobType=RunNotebook",
            headers=headers, json=body)
        loc = r.headers.get("Location")
        print("job started")
        dl = time.time() + 1800
        while time.time() < dl:
            await asyncio.sleep(15)
            s = await http.get(loc, headers=headers)
            b = s.json() if s.text else {}
            if b.get("status") in ("Completed", "Failed", "Cancelled"):
                print("job:", b.get("status"),
                      json.dumps(b.get("failureReason"))[:300])
                break

        token = client.credential.get_token("https://storage.azure.com/.default").token
        r = await http.get(f"{ONELAKE_API_BASE}/{WS}/{LH}/Files/diag/last-error.txt",
                           headers={"Authorization": f"Bearer {token}"})
        print("=== diag output ===")
        print(r.text if r.status_code == 200 else f"(no diag file: {r.status_code})")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
