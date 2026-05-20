"""Compile data-quality tests from a generated delta-gen YAML and run them.

This is the first cut of the YAML -> TestSpec compiler (#55664). It reads the
rules the agent already encoded in the YAML and turns them into SQL checks
against the materialised table, so a PR can carry real evidence the table is
correct:

  - row count > 0
  - NOT NULL columns (nullable: false, or transform: not_null / on_null: reject)
  - natural-key uniqueness (extensions.natural_key: true)
  - domain checks (extensions.allowed_values / in_set, plus any default value)
  - sentinel rows present (extensions.sentinels at the table or stage level)

Tests are DERIVED from the YAML, not hand-written, so they stay in sync with
whatever the agent generated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import yaml


@dataclass
class TestCheck:
    name: str
    sql: str
    # a row is a failure row; the check passes when the query returns 0 rows
    # (or, for row_count, when n > 0 — handled by kind)
    kind: str  # "zero_rows" | "nonzero_count" | "present"
    detail: str = ""


def compile_checks(yaml_config: str, schema: str, table_name: str) -> list[TestCheck]:
    """Walk the YAML and emit a list of TestChecks for the target table."""
    fq = f"{schema}.{table_name}"
    try:
        doc = yaml.safe_load(yaml_config) or {}
    except Exception:
        return []

    checks: list[TestCheck] = [
        TestCheck(
            name="Row count > 0",
            sql=f"SELECT COUNT(*) AS n FROM {fq}",
            kind="nonzero_count",
            detail="table is non-empty",
        )
    ]

    # Collect columns across all stages.
    columns: list[dict[str, Any]] = []
    for stage in doc.get("stages", []) or []:
        for col in stage.get("columns", []) or []:
            if isinstance(col, dict) and col.get("name"):
                columns.append(col)

    natural_key_col = None
    for col in columns:
        name = col["name"]
        ext = col.get("extensions", {}) or {}
        is_not_null = (
            col.get("nullable") is False
            or ext.get("transform") == "not_null"
            or ext.get("on_null") == "reject"
        )
        if is_not_null:
            checks.append(
                TestCheck(
                    name=f"{name} not null",
                    sql=f"SELECT COUNT(*) AS n FROM {fq} WHERE {name} IS NULL",
                    kind="zero_rows",
                    detail="no null values allowed",
                )
            )
        if ext.get("natural_key") is True:
            natural_key_col = name

        allowed = ext.get("allowed_values") or ext.get("in_set")
        if allowed and isinstance(allowed, list):
            vals = list(allowed)
            default = col.get("default")
            if default is not None and default not in vals:
                vals.append(default)
            in_list = ", ".join("'" + str(v).replace("'", "''") + "'" for v in vals)
            checks.append(
                TestCheck(
                    name=f"{name} domain ⊆ {{{', '.join(map(str, vals))}}}",
                    sql=f"SELECT COUNT(*) AS n FROM {fq} WHERE {name} NOT IN ({in_list})",
                    kind="zero_rows",
                    detail="all values within allowed set",
                )
            )

    if natural_key_col:
        checks.append(
            TestCheck(
                name=f"{natural_key_col} unique (no duplicates)",
                sql=(
                    f"SELECT COUNT(*) AS n FROM (SELECT {natural_key_col} FROM {fq} "
                    f"GROUP BY {natural_key_col} HAVING COUNT(*) > 1) d"
                ),
                kind="zero_rows",
                detail="natural key has no duplicates",
            )
        )

    # Sentinels can sit at the doc level or under extensions.
    sentinels = (doc.get("extensions", {}) or {}).get("sentinels") or doc.get("sentinels")
    if sentinels and isinstance(sentinels, list) and natural_key_col:
        in_list = ", ".join("'" + str(v).replace("'", "''") + "'" for v in sentinels)
        checks.append(
            TestCheck(
                name=f"sentinels present ({', '.join(map(str, sentinels))})",
                sql=(
                    f"SELECT COUNT(*) AS n FROM {fq} "
                    f"WHERE {natural_key_col} IN ({in_list})"
                ),
                kind="nonzero_count",
                detail="sentinel rows exist for FK fall-through",
            )
        )

    return checks


async def wait_for_table(execute_sql_query, fq: str, timeout_s: int = 300, interval_s: int = 15) -> bool:
    """Poll the SQL endpoint until the table is queryable.

    A freshly-built table exists in OneLake immediately but the SQL analytics
    endpoint syncs its metadata on a delay — so DQ queries can transiently fail
    with 42S02 'Invalid object name'. Wait that out so the test results reflect
    real data, not lag. Returns True once queryable, False on timeout.
    """
    import asyncio
    import time

    deadline = time.monotonic() + timeout_s
    while True:
        r = await execute_sql_query.func(sql=f"SELECT TOP 1 1 AS ok FROM {fq}")
        err = str(r.get("error") or "")
        if not r.get("error"):
            return True
        if "Invalid object name" not in err and "42S02" not in err:
            # a different error (perms, syntax) — don't spin
            return False
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(interval_s)


async def run_checks(checks: list[TestCheck], execute_sql_query) -> tuple[list[dict], bool]:
    """Run each check via the execute_sql_query tool. Returns (results, all_passed)."""
    results: list[dict] = []
    all_passed = True
    for c in checks:
        r = await execute_sql_query.func(sql=c.sql)
        if r.get("error"):
            results.append({"name": c.name, "value": None, "passed": None, "error": r["error"][:120]})
            all_passed = False
            continue
        n = r["rows"][0][0] if r.get("rows") else None
        if c.kind == "zero_rows":
            passed = (n == 0)
        elif c.kind in ("nonzero_count", "present"):
            passed = (isinstance(n, int) and n > 0)
        else:
            passed = None
        if passed is False:
            all_passed = False
        results.append({"name": c.name, "value": n, "passed": passed})
    return results, all_passed


def format_markdown(results: list[dict], fq: str) -> str:
    """Render the results as a markdown table for a PR description."""
    lines = [
        f"## Agent test results — `{fq}`",
        "",
        "| Check | Value | Status |",
        "|---|---|---|",
    ]
    for r in results:
        if r.get("error"):
            status = "⚠️ error"
            val = r["error"]
        elif r["passed"] is True:
            status = "✅ pass"
            val = r["value"]
        elif r["passed"] is False:
            status = "❌ fail"
            val = r["value"]
        else:
            status = "—"
            val = r["value"]
        lines.append(f"| {r['name']} | {val} | {status} |")
    lines.append("")
    return "\n".join(lines)
