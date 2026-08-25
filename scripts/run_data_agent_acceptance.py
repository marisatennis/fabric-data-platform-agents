"""Run the cross-layer data-agent acceptance harness against a published agent (DA5).

The non-deterministic testing layer in action: ask a published Fabric data agent
the platform's own metrics/counts in natural language, score against ground
truth per medallion layer, and localise the earliest layer that diverges.

Config from the environment (no ids hardcoded — safe to commit):
    DA_AGENT_WORKSPACE   workspace hosting the agent
    DA_AGENT_ID          the published data agent id
    DA_GOLDEN            path to a JSON file: {"silver": {"table": count, ...},
                         "gold": {...}, "bronze": {...}}  (schema-qualify names
                         where they collide, e.g. "dimension.d_store")

Verified live on the Kingsway stack (2026-07-28): 6/6 — silver pos_order 291 /
product 60 / customer 120, gold d_store 11 / d_product 60 / f_sales_line 645,
first_failing_layer None. Answers are non-deterministic, so each check retries.

    python scripts/run_data_agent_acceptance.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from data_platform_agents.evals.data_agent import (  # noqa: E402
    AcceptanceHarness,
    AcceptanceReport,
    FabricDataAgentClient,
    count_checks,
)

RETRIES = 5  # answers are non-deterministic; retry until answerable


def _load_env(path: str = ".env.dataagent") -> None:
    p = os.path.join(os.path.dirname(__file__), path)
    if not os.path.exists(p):
        return
    for line in open(p):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


async def _with_retry(h: AcceptanceHarness, check):
    r = None
    for _ in range(RETRIES):
        r = await h.check(check)
        if r.answerable:
            return r
    return r


async def main() -> int:
    _load_env()
    ws = os.environ.get("DA_AGENT_WORKSPACE")
    agent = os.environ.get("DA_AGENT_ID")
    golden_path = os.environ.get("DA_GOLDEN")
    if not (ws and agent and golden_path):
        sys.exit("set DA_AGENT_WORKSPACE, DA_AGENT_ID, DA_GOLDEN "
                 "(see scripts/.env.dataagent.example)")
    golden = json.load(open(golden_path))

    checks = []
    for layer in ("bronze", "silver", "gold"):
        if golden.get(layer):
            checks += count_checks(layer, golden[layer])

    h = AcceptanceHarness(FabricDataAgentClient(workspace_id=ws, data_agent_id=agent),
                          tolerance=0.001)
    results = [await _with_retry(h, c) for c in checks]
    report = AcceptanceReport(engagement=os.environ.get("DA_ENGAGEMENT", ""),
                              results=results)

    for r in results:
        mark = {"correct": "OK ", "wrong": "XX ", "unanswerable": "?? ",
                "answered": ".  ", "error": "!! "}.get(r.verdict, "?  ")
        print(f"  {mark}[{r.layer}] {r.subject}: {r.parsed} vs {r.golden} -> {r.verdict}")
    print(f"\n{report.summary_line()}")
    print(f"first failing layer: {report.first_failing_layer()}")
    return 0 if report.wrong == 0 and not report.first_failing_layer() else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
