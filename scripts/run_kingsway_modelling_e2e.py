"""Kingsway modelling e2e — SourceProfiler → Modeller → SourceToTargetMapper, live.

Stage 2 of the pipeline eval: takes a requirements catalogue (golden, or the
one a live discovery run produced), profiles the fixture's 8 source CSVs
through SqliteSourceConnector (empty string → NULL, per the bronze load
manifest), then drives the three modelling agents through their real
BaseAgent contracts with the LLM judgement overlays ON
(narrate_findings / refine_types / resolve_lineage).

Scores against the fixture's ground truth:
  - planted DQ issues found / missed (examples/engagements/kingsway/source-data/planted-dq-issues.md)
  - inferred join keys verified / unresolved (mapper output)
  - mapping files rendered (written to <out>/mapping/)

Needs a live backend (LLM_BACKEND=azure_openai + AZURE_OPENAI_* env) unless
--no-judgement, which keeps the whole run deterministic.

Run:
    .venv/bin/python scripts/run_kingsway_modelling_e2e.py \
        --catalog examples/engagements/kingsway/expected/requirements-catalog.yaml \
        --out runs/<id>/modelling-golden
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sqlite3
import sys
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

load_dotenv(REPO_ROOT / ".env")

from data_platform_agents.core.base_agent import AgentContext  # noqa: E402
from data_platform_agents.core.runtime import AgentRuntime  # noqa: E402
from data_platform_agents.discovery.schemas.catalog import (  # noqa: E402
    RequirementsCatalog,
)
from data_platform_agents.modelling.agents import (  # noqa: E402
    Modeller,
    SourceProfiler,
    SourceToTargetMapper,
)
from data_platform_agents.modelling.profiling.connectors import (  # noqa: E402
    SqliteSourceConnector,
)

FIXTURE = REPO_ROOT / "examples" / "engagements" / "kingsway"
SOURCE_DATA = FIXTURE / "source-data"

# CSVs per source system (mirrors source-data/load-manifest.md).
SOURCE_TABLES: dict[str, list[str]] = {
    "pos": ["customers", "orders", "order_lines"],
    "product_master": ["products", "categories"],
    "store_master": ["stores"],
    "inventory": ["stock_daily", "stock_receipts"],
}

# Within-source FK hints. Cross-source references (order_lines.sku → products,
# orders/stock_daily.store_id → stores) are deliberately listed separately:
# the profiler checks referential gaps against tables in the SAME connector
# only, so these are structurally invisible to it — the runner cross-checks
# them itself and scores the miss.
FK_HINTS: dict[str, list[tuple[str, str, str, str]]] = {
    "pos": [
        ("order_lines", "order_id", "orders", "order_id"),
        ("orders", "customer_id", "customers", "customer_id"),
    ],
    "product_master": [("products", "category_id", "categories", "category_id")],
    "store_master": [],
    "inventory": [],
}

CROSS_SOURCE_REFS: list[tuple[str, str, str, str]] = [
    ("order_lines", "sku", "products", "sku"),        # DQ-003
    ("orders", "store_id", "stores", "store_id"),      # DQ-004
    ("stock_daily", "store_id", "stores", "store_id"),  # DQ-004
]

# Keywords mapping a catalogue source's name/description to a source system.
SOURCE_SLUG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "pos": ("pos", "vista", "checkout", "till", "order"),
    "product_master": ("product", "merlin", "pim", "sku"),
    "store_master": ("store list", "property", "store master", "sharepoint"),
    "inventory": ("stock", "wms", "stockroom", "inventory"),
}

# Ground truth: planted issue id → (table, column-or-None) signature we expect
# a finding to reference. DQ-003/004 span sources (see CROSS_SOURCE_REFS).
PLANTED = {
    "DQ-001": ("orders", "customer_id"),
    "DQ-002": ("products", "sku"),
    "DQ-003": ("order_lines", "sku"),
    "DQ-004": ("stores", "store_id"),
    "DQ-005a": ("stock_daily", "qty_on_hand"),
    "DQ-005b": ("stock_daily", "qty_on_hand"),
    "DQ-006": ("customers", "loyalty_id"),
}


def _coerce(value: str) -> object:
    if value == "":
        return None
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value


def load_source(slug: str) -> SqliteSourceConnector:
    """Load one source system's CSVs into an in-memory SQLite database."""
    conn = sqlite3.connect(":memory:")
    for table in SOURCE_TABLES[slug]:
        path = SOURCE_DATA / slug / f"{table}.csv"
        with path.open(newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            rows = [[_coerce(v) for v in row] for row in reader]
        cols = ", ".join(f'"{c}"' for c in header)
        conn.execute(f'CREATE TABLE "{table}" ({cols})')
        placeholders = ", ".join("?" for _ in header)
        conn.executemany(
            f'INSERT INTO "{table}" VALUES ({placeholders})', rows
        )
    conn.commit()
    return SqliteSourceConnector(conn, system_name=slug)


def map_sources_to_slugs(catalog: RequirementsCatalog) -> dict[str, str]:
    """Best-effort source-id → source-system-slug mapping by name keywords."""
    mapping: dict[str, str] = {}
    taken: set[str] = set()
    for source in catalog.sources:
        text = f"{source.name} {getattr(source, 'description', '')}".lower()
        best = None
        for slug, keywords in SOURCE_SLUG_KEYWORDS.items():
            if slug in taken:
                continue
            if any(k in text for k in keywords):
                best = slug
                break
        if best:
            mapping[source.id] = best
            taken.add(best)
    return mapping


def score_findings(profiler_findings: list) -> dict:
    """Match profiler-emitted DQ findings against the planted ground truth.

    Scores what the profiler actually derived this run — NOT the catalogue's
    data_quality_findings section, which on a golden-catalog run already
    contains the planted answers.
    """
    findings = [
        {
            "id": f.id,
            "severity": getattr(f, "severity", None),
            "text": " ".join(
                str(getattr(f, attr, "") or "")
                for attr in ("issue", "impact", "remediation", "description")
            ).lower(),
        }
        for f in profiler_findings
    ]
    results = {}
    for planted_id, (table, column) in PLANTED.items():
        hit = next(
            (
                f["id"]
                for f in findings
                if (table in f["text"] or table.rstrip("s") in f["text"])
                and (column is None or column in f["text"])
            ),
            None,
        )
        results[planted_id] = hit
    return {
        "planted_total": len(PLANTED),
        "found": sum(1 for v in results.values() if v),
        "matches": results,
        "findings_produced": len(findings),
    }


def cross_source_truth(connectors: dict[str, SqliteSourceConnector]) -> list[dict]:
    """Deterministic ground-truth cross-checks the profiler cannot see."""
    all_rows: dict[str, list[dict]] = {}
    for conn in connectors.values():
        for table in conn.list_tables():
            all_rows[table] = conn.fetch_rows(table)
    out = []
    for from_table, from_col, to_table, to_col in CROSS_SOURCE_REFS:
        targets = {r[to_col] for r in all_rows[to_table] if r[to_col] is not None}
        orphans = sorted(
            {
                str(r[from_col])
                for r in all_rows[from_table]
                if r[from_col] is not None and r[from_col] not in targets
            }
        )
        out.append(
            {
                "ref": f"{from_table}.{from_col} -> {to_table}.{to_col}",
                "orphan_values": orphans,
            }
        )
    return out


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--catalog",
        default=str(FIXTURE / "expected" / "requirements-catalog.yaml"),
        help="Requirements catalogue to model from (golden or discovery output)",
    )
    parser.add_argument("--out", required=True, help="Run directory (created)")
    parser.add_argument(
        "--no-judgement",
        action="store_true",
        help="Skip the LLM overlays — fully deterministic run",
    )
    args = parser.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    catalog = RequirementsCatalog.model_validate(
        yaml.safe_load(Path(args.catalog).read_text())
    )
    runtime = AgentRuntime()
    judgement = not args.no_judgement

    report: dict = {
        "run": {
            "fixture": "kingsway",
            "stage": "modelling",
            "catalog": str(args.catalog),
            "backend": runtime.backend_name,
            "judgement_overlays": judgement,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        },
        "stages": [],
    }

    connectors = {slug: load_source(slug) for slug in SOURCE_TABLES}
    report["cross_source_ground_truth"] = cross_source_truth(connectors)

    slug_by_source = map_sources_to_slugs(catalog)
    report["source_mapping"] = slug_by_source
    print(f"catalog sources mapped: {slug_by_source}", flush=True)

    # ---- 1. profile every mapped source -----------------------------------
    profiler = SourceProfiler(runtime)
    profiles = []
    all_findings: list = []
    profiled_slugs: set[str] = set()
    for source_id, slug in slug_by_source.items():
        t0 = time.time()
        result = await profiler.execute(
            f"Profile source {source_id} ({slug})",
            AgentContext(
                workflow_id="kingsway-modelling",
                artifacts={
                    "catalog": catalog,
                    "source_id": source_id,
                    "connector": connectors[slug],
                    "foreign_key_hints": FK_HINTS[slug],
                },
                metadata={"narrate_findings": judgement},
            ),
        )
        entry = {
            "stage": f"profile:{slug}",
            "source_id": source_id,
            "success": result.success,
            "seconds": round(time.time() - t0, 1),
            "output": result.output if result.success else None,
            "error": result.error,
        }
        report["stages"].append(entry)
        print(f"  profile {slug}: {'ok' if result.success else result.error}",
              flush=True)
        if result.success:
            catalog = result.artifacts["catalog"]
            profiles.append(result.artifacts["profile_report"])
            all_findings.extend(result.artifacts["quality_findings"])
            profiled_slugs.add(slug)

    unmapped = sorted(set(SOURCE_TABLES) - profiled_slugs)
    if unmapped:
        print(f"  ⚠ source systems never profiled: {unmapped}", flush=True)
    report["unprofiled_source_systems"] = unmapped
    report["dq_eval"] = score_findings(all_findings)

    # ---- 2. model ----------------------------------------------------------
    modeller = Modeller(runtime)
    t0 = time.time()
    modelled = await modeller.execute(
        "Build the Kingsway logical model",
        AgentContext(
            workflow_id="kingsway-modelling",
            artifacts={"catalog": catalog, "profiles": profiles},
            metadata={"refine_types": judgement},
        ),
    )
    report["stages"].append(
        {
            "stage": "modeller",
            "success": modelled.success,
            "seconds": round(time.time() - t0, 1),
            "output": modelled.output if modelled.success else None,
            "error": modelled.error,
        }
    )
    print(f"  modeller: {'ok ' + str(modelled.output) if modelled.success else modelled.error}",
          flush=True)
    if not modelled.success:
        (out_dir / "run-report.json").write_text(json.dumps(report, indent=2))
        return 1

    # ---- 3. map ------------------------------------------------------------
    mapper = SourceToTargetMapper(runtime)
    t0 = time.time()
    mapped = await mapper.execute(
        "Render the Kingsway mapping files",
        AgentContext(
            workflow_id="kingsway-modelling",
            artifacts={
                "logical_model": modelled.artifacts["logical_model"],
                "catalog": catalog,
                "profiles": profiles,
            },
            metadata={"resolve_lineage": judgement},
        ),
    )
    report["stages"].append(
        {
            "stage": "mapper",
            "success": mapped.success,
            "seconds": round(time.time() - t0, 1),
            "output": mapped.output if mapped.success else None,
            "error": mapped.error,
        }
    )
    print(f"  mapper: {'ok ' + str(mapped.output) if mapped.success else mapped.error}",
          flush=True)
    if not mapped.success:
        (out_dir / "run-report.json").write_text(json.dumps(report, indent=2))
        return 1

    mapping_dir = out_dir / "mapping"
    for mf in mapped.artifacts["mapping_files"]:
        target = mapping_dir / mf.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(mf.content)
    report["mapping_files_written"] = len(mapped.artifacts["mapping_files"])

    # persist the enriched catalogue for the planning stage
    (out_dir / "enriched-catalog.yaml").write_text(
        yaml.safe_dump(catalog.model_dump(mode="json"), sort_keys=False)
    )

    report["run"]["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    (out_dir / "run-report.json").write_text(json.dumps(report, indent=2))

    dq = report["dq_eval"]
    print(
        f"\nplanted DQ found: {dq['found']}/{dq['planted_total']}  "
        f"keys verified: {mapped.output['keys_verified']}  "
        f"unresolved: {mapped.output['keys_unresolved']}  "
        f"mapping files: {report['mapping_files_written']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
