"""Compile data-quality tests from a generated delta-gen YAML and run them.

YAML -> TestSpec compiler (#55664) + fact-aware checks (#55919) +
non-vacuous-pass guards (#55916).

Tests are DERIVED from the YAML, not hand-written, so they stay in sync with
whatever the agent generated. The compiled checks are run against the
materialised table after the build, and the results are embedded in the PR.

Check kinds emitted:

  Dimension / generic (already supported):
    - row count > 0
    - NOT NULL columns
    - domain (allowed_values / in_set)
    - sentinel rows present

  Fact-aware (#55919):
    - FK referential integrity — LEFT JOIN dim ... WHERE dim_pk IS NULL,
      excluding sentinel rows. One per FK.
    - Grain uniqueness — covers composite-grain facts (declared via the
      check_duplicates stage plugin's natural_keys) AND single-natural-key
      dimensions. One check.

  Non-vacuous-pass guard (#55916):
    - Every zero_rows check returns (violations, sampled) in a single query;
      a "0 violations on 0 sampled rows" result is flagged ⚠️ vacuous, not pass.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass
class TestCheck:
    name: str
    sql: str
    # Result interpretation:
    #   zero_rows      -> query returns (violations, sampled); pass = violations==0
    #                     AND sampled>0; sampled==0 is vacuous.
    #   nonzero_count  -> query returns (n,); pass = n>0.
    #   present        -> alias for nonzero_count (kept for back-compat).
    kind: str
    detail: str = ""
    threshold: float | None = None
    max_delta: int | None = None
    # pytest sees a class named Test* and tries to collect it; tell it not to.
    __test__ = False


# ---------------------------------------------------------------------------
# YAML walkers
# ---------------------------------------------------------------------------

# A FK column whose sentinel rate exceeds this is treated as a failed join,
# not a healthy fallback. 0.50 is a generous bar; in practice a clean build
# is near 0%, and we saw 100% in the wild on f_aum_snapshot.FK_ProductID.
_DEFAULT_SENTINEL_FAIL_FRACTION = 0.50

_FK_PREFIX = "FK_"
# Two FK expression shapes are valid in the wild:
#   1. BM style:    COALESCE(d_alias.dim_pk, 'SENTINEL')     - sentinel in expr
#   2. Agent style: d_alias.dim_pk                            - sentinel via the
#                                                              column's default
_SENTINEL_EXPR_RE = re.compile(
    r"COALESCE\(\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*,\s*'([^']+)'",
    re.IGNORECASE,
)
_BARE_REF_RE = re.compile(r"^\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*$")
_JOIN_RIGHT_RE = re.compile(r"^([A-Za-z_]\w*)\.([A-Za-z_]\w*)$")


def resolve_sentinel_rate_threshold(
    settings: dict[str, Any] | None = None,
    environ: dict[str, str] | None = None,
) -> float:
    """Resolve env > settings > 50% and reject nonsensical percentages."""
    env = environ if environ is not None else os.environ
    raw: Any = env.get("SENTINEL_RATE_THRESHOLD")
    if raw is None:
        if settings is None:
            path = (
                Path(__file__).resolve().parents[4] / "config" / "settings.yaml"
            )
            settings = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        raw = (settings.get("yaml_tests") or {}).get("sentinel_rate_threshold")
    if raw is None:
        return _DEFAULT_SENTINEL_FAIL_FRACTION
    value = float(str(raw).rstrip("%"))
    if isinstance(raw, str) and raw.endswith("%"):
        value /= 100
    if not 0 < value <= 1:
        raise ValueError("sentinel rate threshold must be greater than 0 and at most 1")
    return value


def _iter_stages(doc: dict) -> list[dict]:
    return [s for s in (doc.get("stages") or []) if isinstance(s, dict)]


def _iter_columns(doc: dict) -> list[dict]:
    cols: list[dict] = []
    for stage in _iter_stages(doc):
        for col in stage.get("columns", []) or []:
            if isinstance(col, dict) and col.get("name"):
                cols.append(col)
    return cols


def _extract_grain(doc: dict) -> list[str]:
    """Find the grain columns for the target table.

    Priority:
      1. Explicit composite grain: a stage with extensions.stage_plugin =
         'check_duplicates' and a natural_keys list — used by fact tables.
      2. Top-level extensions.grain (if ever set).
      3. Columns flagged natural: true (or extensions.natural_key: true) —
         the dim case, may be one or many.
    """
    for stage in _iter_stages(doc):
        ext = stage.get("extensions") or {}
        if ext.get("stage_plugin") == "check_duplicates":
            keys = ext.get("natural_keys") or []
            if keys:
                return [str(k) for k in keys]

    top_ext = doc.get("extensions") or {}
    if isinstance(top_ext.get("grain"), list) and top_ext["grain"]:
        return [str(k) for k in top_ext["grain"]]

    grain: list[str] = []
    for col in _iter_columns(doc):
        ext = col.get("extensions") or {}
        if col.get("natural") is True or ext.get("natural_key") is True:
            name = col.get("name")
            if name and name not in grain:
                grain.append(name)
    return grain


def _extract_fks(doc: dict) -> list[dict]:
    """Walk joins + FK_* columns and return one entry per FK.

    Each entry is {fk_col, dim_schema, dim_table, dim_pk, sentinel}.
    The dim's schema is inferred from its alias: d_* -> dimension, f_* -> fact.
    """
    # Build alias -> dim_pk from joins. The dim alias matches the join.source.
    join_pk: dict[str, str] = {}
    for stage in _iter_stages(doc):
        for j in stage.get("joins", []) or []:
            alias = (j.get("source") or "").strip()
            for cond in j.get("conditions", []) or []:
                m = _JOIN_RIGHT_RE.match(str(cond.get("right", "")).strip())
                if m and m.group(1) == alias:
                    join_pk[alias] = m.group(2)
                    break

    fks: list[dict] = []
    seen: set[str] = set()
    for col in _iter_columns(doc):
        fk_col = col["name"]
        if not fk_col.startswith(_FK_PREFIX):
            continue
        col_default = col.get("default")  # agent style stores the sentinel here
        for inp in col.get("inputs", []) or []:
            expr = inp.get("expression") or ""
            dim_alias = dim_pk = sentinel = None

            m = _SENTINEL_EXPR_RE.search(expr)
            if m:
                dim_alias, dim_pk, sentinel = m.group(1), m.group(2), m.group(3)
            else:
                # Bare alias.pk reference; sentinel comes from the column
                # default. Skip ${defaults.*} placeholders — the engine
                # substitutes them at runtime, so the literal text would not
                # match any row and every fact row would falsely count as an
                # orphan.
                m2 = _BARE_REF_RE.match(expr)
                if (
                    m2
                    and isinstance(col_default, str)
                    and not col_default.startswith("${")
                ):
                    dim_alias, dim_pk = m2.group(1), m2.group(2)
                    sentinel = col_default

            if not dim_alias:
                continue

            # The expression should reference an aliased dim PK that we also
            # saw in a join. If joins disagree, prefer the expression — it is
            # what the engine actually emits.
            join_pk.setdefault(dim_alias, dim_pk)
            if dim_alias.startswith("f_"):
                dim_schema = "fact"
            else:
                dim_schema = "dimension"
            if fk_col in seen:
                break
            seen.add(fk_col)
            fks.append(
                {
                    "fk_col": fk_col,
                    "dim_schema": dim_schema,
                    "dim_table": dim_alias,
                    "dim_pk": dim_pk,
                    "sentinel": sentinel,
                }
            )
            break
    return fks


def _extract_unresolved_fk_sentinels(doc: dict) -> list[dict[str, str]]:
    """Read BM's check_unresolved_fks plugin and its FK sentinel declarations."""
    plugin_stages = [
        stage
        for stage in _iter_stages(doc)
        if (stage.get("extensions") or {}).get("stage_plugin")
        == "check_unresolved_fks"
    ]
    if not plugin_stages:
        return []

    declared: dict[str, str] = {}
    for column in _iter_columns(doc):
        name = str(column.get("name") or "")
        sentinel = column.get("default")
        if (
            name.startswith(_FK_PREFIX)
            and isinstance(sentinel, str)
            and not sentinel.startswith("${")
        ):
            declared[name] = sentinel

    for stage in plugin_stages:
        extensions = stage.get("extensions") or {}
        for entry in extensions.get("checks") or []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("column") or entry.get("fk_column") or entry.get("name")
            sentinel = (
                entry.get("sentinel")
                or entry.get("sentinel_value")
                or entry.get("default")
            )
            if name and sentinel is not None:
                declared[str(name)] = str(sentinel)
    return [
        {"fk_col": name, "sentinel": sentinel}
        for name, sentinel in declared.items()
    ]


# ---------------------------------------------------------------------------
# SQL emitters
# ---------------------------------------------------------------------------

def _q(s: str) -> str:
    """SQL-escape a single-quoted literal."""
    return s.replace("'", "''")


def _zero_rows_sql(
    violation_expr: str,
    from_clause: str,
    sample_filter: str | None = None,
) -> str:
    """Emit a SELECT that returns (violations, sampled) in one round-trip.

    `from_clause` is the FROM/JOIN body (without the leading FROM keyword).
    `violation_expr` is the per-row boolean expression that counts as a
    violation. `sample_filter`, when given, restricts the sampled-rows count
    to rows where the check actually applies — used for checks that skip
    NULLs (e.g. domain checks on nullable columns), so an all-NULL column
    surfaces as vacuous instead of silently passing (#55916).
    """
    if sample_filter is None:
        sampled = "COUNT(*)"
    else:
        sampled = f"SUM(CASE WHEN {sample_filter} THEN 1 ELSE 0 END)"
    return (
        f"SELECT SUM(CASE WHEN {violation_expr} THEN 1 ELSE 0 END) AS violations, "
        f"{sampled} AS sampled FROM {from_clause}"
    )


def _grain_unique_sql(fq: str, grain: list[str]) -> str:
    """Composite-grain uniqueness in a single (violations, sampled) query."""
    cols = ", ".join(grain)
    return (
        f"SELECT "
        f"(SELECT COUNT(*) FROM (SELECT {cols} FROM {fq} "
        f"GROUP BY {cols} HAVING COUNT(*) > 1) d) AS violations, "
        f"(SELECT COUNT(*) FROM {fq}) AS sampled"
    )


def _fk_orphan_sql(fq: str, fk: dict) -> str:
    """LEFT JOIN orphan check, excluding sentinel rows."""
    sent = _q(fk["sentinel"])
    dim_fq = f"{fk['dim_schema']}.{fk['dim_table']}"
    return (
        f"SELECT "
        f"SUM(CASE WHEN d.{fk['dim_pk']} IS NULL "
        f"AND f.{fk['fk_col']} <> '{sent}' THEN 1 ELSE 0 END) AS violations, "
        f"COUNT(*) AS sampled "
        f"FROM {fq} f LEFT JOIN {dim_fq} d ON f.{fk['fk_col']} = d.{fk['dim_pk']}"
    )


# ---------------------------------------------------------------------------
# Public compile entrypoint
# ---------------------------------------------------------------------------

def compile_checks(
    yaml_config: str,
    schema: str,
    table_name: str,
    *,
    sentinel_rate_threshold: float | None = None,
) -> list[TestCheck]:
    """Walk the YAML and emit a list of TestChecks for the target table."""
    fq = f"{schema}.{table_name}"
    try:
        doc = yaml.safe_load(yaml_config) or {}
    except Exception:
        return []

    incremental = doc.get("incremental") or {}
    filter_mode = incremental.get("filter_mode")
    is_incremental = isinstance(incremental, dict) and filter_mode not in (None, "none")
    if is_incremental:
        max_delta = incremental.get("row_count_delta_max")
        checks: list[TestCheck] = [
            TestCheck(
                name="Incremental row count delta > 0",
                sql=(
                    "SELECT TOP 1 row_count_before, row_count_after "
                    "FROM log.deltagen_run_metrics "
                    f"WHERE table_name = '{_q(table_name)}' ORDER BY started_at DESC"
                ),
                kind="row_count_delta",
                detail="post-load row count must increase by a plausible delta",
                max_delta=int(max_delta) if max_delta is not None else None,
            )
        ]
    else:
        checks = [
            TestCheck(
                name="Row count > 0",
                sql=f"SELECT COUNT(*) AS n FROM {fq}",
                kind="nonzero_count",
                detail="table is non-empty",
            )
        ]

    columns = _iter_columns(doc)

    # Per-column checks: NOT NULL + domain.
    for col in columns:
        name = col["name"]
        ext = col.get("extensions") or {}
        is_not_null = (
            col.get("nullable") is False
            or ext.get("transform") == "not_null"
            or ext.get("on_null") == "reject"
        )
        if is_not_null:
            checks.append(
                TestCheck(
                    name=f"{name} not null",
                    sql=_zero_rows_sql(f"{name} IS NULL", fq),
                    kind="zero_rows",
                    detail="no null values allowed",
                )
            )

        allowed = ext.get("allowed_values") or ext.get("in_set")
        if allowed and isinstance(allowed, list):
            vals = list(allowed)
            default = col.get("default")
            # The engine substitutes ${defaults.*} at runtime — adding the
            # literal placeholder text as an allowed value would mask real
            # violations on BM-shaped YAMLs.
            if (
                default is not None
                and not (isinstance(default, str) and default.startswith("${"))
                and default not in vals
            ):
                vals.append(default)
            in_list = ", ".join("'" + _q(str(v)) + "'" for v in vals)
            # NULL is NOT counted as a violation (NULL NOT IN (...) is
            # unknown). For nullable columns we also restrict `sampled` to
            # non-NULL rows so an all-NULL column surfaces as vacuous
            # instead of silently passing (#55916). For non-nullable columns
            # the separate not-null check catches the NULL case directly.
            is_nullable = col.get("nullable") is not False and not is_not_null
            sample_filter = f"{name} IS NOT NULL" if is_nullable else None
            checks.append(
                TestCheck(
                    name=f"{name} domain ⊆ {{{', '.join(map(str, vals))}}}",
                    sql=_zero_rows_sql(
                        f"{name} IS NOT NULL AND {name} NOT IN ({in_list})",
                        fq,
                        sample_filter=sample_filter,
                    ),
                    kind="zero_rows",
                    detail="all non-null values within allowed set",
                )
            )

    # Grain uniqueness — covers both composite-grain facts and single-NK dims.
    grain = _extract_grain(doc)
    if grain:
        cols_lbl = ", ".join(grain)
        checks.append(
            TestCheck(
                name=f"grain {{{cols_lbl}}} unique (no duplicates)",
                sql=_grain_unique_sql(fq, grain),
                kind="zero_rows",
                detail="grain has no duplicate rows",
            )
        )

    # FK referential integrity + sentinel-rate guardrail — one pair per
    # FK_* column on a fact. The orphan check confirms non-sentinel FKs
    # resolve to a dim PK; the sentinel-rate check catches the *opposite*
    # failure mode: a join that is silently 100% mis-aligned and falls
    # through to the sentinel on every row.
    fks = _extract_fks(doc)
    threshold = (
        sentinel_rate_threshold
        if sentinel_rate_threshold is not None
        else resolve_sentinel_rate_threshold()
    )
    for fk in fks:
        dim_fq = f"{fk['dim_schema']}.{fk['dim_table']}"
        checks.append(
            TestCheck(
                name=f"{fk['fk_col']} → {dim_fq}.{fk['dim_pk']} (no orphans)",
                sql=_fk_orphan_sql(fq, fk),
                kind="zero_rows",
                detail="every non-sentinel FK resolves to a dim PK",
            )
        )
        sent = _q(fk["sentinel"])
        checks.append(
            TestCheck(
                name=f"{fk['fk_col']} sentinel rate < {int(threshold * 100)}% (join healthy)",
                sql=_zero_rows_sql(f"{fk['fk_col']} = '{sent}'", fq),
                kind="sentinel_rate",
                threshold=threshold,
                detail=(
                    f"reports {fk['sentinel']!r} count; fails if it exceeds "
                    f"{int(threshold * 100)}% of sampled rows "
                    "(silent mis-aligned join)"
                ),
            )
        )

    # BM also declares unresolved-FK checks as a stage plugin.  Those YAMLs
    # may not expose enough join metadata for an orphan query, but the plugin
    # still gives us a deterministic sentinel-rate assertion per FK.
    compiled_rate_columns = {fk["fk_col"] for fk in fks}
    for fk in _extract_unresolved_fk_sentinels(doc):
        if fk["fk_col"] in compiled_rate_columns:
            continue
        sent = _q(fk["sentinel"])
        checks.append(
            TestCheck(
                name=(
                    f"{fk['fk_col']} sentinel rate < {int(threshold * 100)}% "
                    "(join healthy)"
                ),
                sql=_zero_rows_sql(f"{fk['fk_col']} = '{sent}'", fq),
                kind="sentinel_rate",
                threshold=threshold,
                detail=(
                    f"check_unresolved_fks reports {fk['sentinel']!r} count; "
                    f"fails at {int(threshold * 100)}% of sampled rows"
                ),
            )
        )

    # Sentinels present — uses the first grain column as the lookup key.
    sentinels = (doc.get("extensions") or {}).get("sentinels") or doc.get("sentinels")
    if sentinels and isinstance(sentinels, list) and grain:
        first_grain = grain[0]
        in_list = ", ".join("'" + _q(str(v)) + "'" for v in sentinels)
        checks.append(
            TestCheck(
                name=f"sentinels present ({', '.join(map(str, sentinels))})",
                sql=(
                    f"SELECT COUNT(*) AS n FROM {fq} "
                    f"WHERE {first_grain} IN ({in_list})"
                ),
                kind="nonzero_count",
                detail="sentinel rows exist for FK fall-through",
            )
        )

    return checks


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------

async def wait_for_table(
    execute_sql_query, fq: str, timeout_s: int = 300, interval_s: int = 15
) -> bool:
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
            return False
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(interval_s)


def _interpret_row(c: TestCheck, row: list) -> dict:
    """Interpret a result row given the check's kind."""
    if c.kind in ("zero_rows", "sentinel_rate"):
        # 2-col: (violations, sampled). Tolerate a 1-col legacy row.
        if row is None:
            return {"violations": None, "sampled": None, "passed": None}
        violations = row[0]
        sampled = row[1] if len(row) > 1 else None
        # SQL Server returns NULL for SUM over zero rows.
        if violations is None:
            violations = 0
        if sampled is None and len(row) > 1:
            sampled = 0
        return {"violations": violations, "sampled": sampled, "passed": None}
    if c.kind == "row_count_delta":
        before = row[0] if row and len(row) > 0 else None
        after = row[1] if row and len(row) > 1 else None
        return {
            "violations": None,
            "sampled": after,
            "passed": None,
            "before": before,
            "after": after,
        }
    # nonzero_count / present — 1-col.
    n = row[0] if row else None
    return {"violations": None, "sampled": n, "passed": None, "_n": n}


async def run_checks(
    checks: list[TestCheck], execute_sql_query
) -> tuple[list[dict], bool]:
    """Run each check. Returns (results, all_passed).

    A result is a dict with: name, kind, violations, sampled, passed, vacuous,
    error. `passed` is True/False/None (None = error/vacuous).
    """
    results: list[dict] = []
    all_passed = True

    for c in checks:
        r = await execute_sql_query.func(sql=c.sql)
        if r.get("error"):
            results.append(
                {
                    "name": c.name,
                    "kind": c.kind,
                    "violations": None,
                    "sampled": None,
                    "passed": None,
                    "vacuous": False,
                    "error": str(r["error"])[:200],
                }
            )
            all_passed = False
            continue

        rows = r.get("rows") or []
        first_row = rows[0] if rows else None
        interp = _interpret_row(c, first_row)

        if c.kind == "zero_rows":
            violations = interp["violations"]
            sampled = interp["sampled"]
            vacuous = sampled is not None and sampled == 0
            passed = (violations == 0) and not vacuous
            if not passed and not vacuous:
                all_passed = False
            results.append(
                {
                    "name": c.name,
                    "kind": c.kind,
                    "violations": violations,
                    "sampled": sampled,
                    "passed": False if not passed and not vacuous else (True if passed else None),
                    "vacuous": vacuous,
                }
            )
        elif c.kind == "sentinel_rate":
            # 2-col result: (sentinel_count, sampled).
            violations = interp["violations"]  # = sentinel_count
            sampled = interp["sampled"]
            vacuous = sampled is not None and sampled == 0
            rate = (violations / sampled) if sampled else 0.0
            threshold = c.threshold or _DEFAULT_SENTINEL_FAIL_FRACTION
            passed = (rate < threshold) and not vacuous
            if not passed and not vacuous:
                all_passed = False
            results.append(
                {
                    "name": c.name,
                    "kind": c.kind,
                    "violations": violations,
                    "sampled": sampled,
                    "rate": rate,
                    "passed": False if not passed and not vacuous else (True if passed else None),
                    "vacuous": vacuous,
                }
            )
        elif c.kind == "row_count_delta":
            before = interp["before"]
            after = interp["after"]
            delta = (
                after - before
                if isinstance(before, int) and isinstance(after, int)
                else None
            )
            passed = (
                delta is not None
                and delta > 0
                and (c.max_delta is None or delta <= c.max_delta)
            )
            if not passed:
                all_passed = False
            results.append(
                {
                    "name": c.name,
                    "kind": c.kind,
                    "violations": None,
                    "sampled": after,
                    "before": before,
                    "after": after,
                    "delta": delta,
                    "passed": passed,
                    "vacuous": False,
                }
            )
        else:
            # nonzero_count / present
            n = interp.get("_n")
            passed = isinstance(n, int) and n > 0
            if not passed:
                all_passed = False
            results.append(
                {
                    "name": c.name,
                    "kind": c.kind,
                    "violations": None,
                    "sampled": n,
                    "passed": passed,
                    "vacuous": False,
                }
            )

    return results, all_passed


def format_markdown(results: list[dict], fq: str) -> str:
    """Render the results as a markdown table for a PR description.

    Columns:
      Check | Violating rows | Sampled rows | Status
    Status:
      ✅ pass        — violations == 0 on >0 sampled rows
      ❌ fail        — violations > 0
      ⚠️ vacuous     — 0 violations because 0 rows were sampled (don't trust)
      ⚠️ error       — query failed
    """
    lines = [
        f"## Agent test results — `{fq}`",
        "",
        "| Check | Violating rows | Sampled rows | Status |",
        "|---|---|---|---|",
    ]
    for r in results:
        name = r["name"]
        if r.get("error"):
            lines.append(f"| {name} | — | — | ⚠️ error: {r['error']} |")
            continue

        if r.get("vacuous"):
            status = "⚠️ vacuous (0 rows sampled)"
        elif r["passed"] is True:
            status = "✅ pass"
        elif r["passed"] is False:
            status = "❌ fail"
        else:
            status = "—"

        if r["kind"] == "zero_rows":
            v = "0" if r["violations"] == 0 else str(r["violations"])
            s = "—" if r["sampled"] is None else str(r["sampled"])
            lines.append(f"| {name} | {v} | {s} | {status} |")
        elif r["kind"] == "sentinel_rate":
            v = "0" if r["violations"] == 0 else str(r["violations"])
            s = "—" if r["sampled"] is None else str(r["sampled"])
            rate_pct = f" ({r.get('rate', 0) * 100:.0f}%)" if r.get("sampled") else ""
            lines.append(f"| {name} | {v}{rate_pct} | {s} | {status} |")
        else:
            n = "—" if r["sampled"] is None else str(r["sampled"])
            lines.append(f"| {name} | — | {n} | {status} |")

    lines.append("")
    return "\n".join(lines)
