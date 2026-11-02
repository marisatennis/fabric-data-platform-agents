"""The planted data-quality issue menu.

Each kind is a pair of functions over an in-memory dataset
(``dict[table_name, list[row_dict]]``):

- ``plant(dataset, issue, rng)`` — mutate the dataset so the issue exists,
  and fill ``issue.signature`` with the exact, checkable facts of what was
  planted (which keys, how many rows, which entity/day).
- ``verify(dataset, issue)`` — re-derive the facts from the dataset and
  compare with the signature. Returns a list of problems (empty = good).

Planting is deterministic (seeded RNG) and verification runs both right
after generation and in the fixture checker — a planted issue can never
silently vanish (the failure mode the Kingsway build hit twice by hand).

The lesson encoded here: **coverage by construction, then verified** —
never "probably present because the random draw usually produces it".
"""

from __future__ import annotations

import random
from typing import Callable

from .schemas import PlantedIssue

Dataset = dict[str, list[dict]]
Problems = list[str]


def _rows(ds: Dataset, table: str) -> list[dict]:
    if table not in ds:
        raise KeyError(f"planted issue targets unknown table {table!r}")
    return ds[table]


# --- orphan_child_fk --------------------------------------------------------
# Event lines reference keys that have been purged from a reference table.
# params: fk column on the child, parent table, parent key column.


def plant_orphan_child_fk(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    child = _rows(ds, issue.table)
    fk = issue.column or "sku"
    parent_table = issue.signature["parent_table"]
    parent_key = issue.signature["parent_key"]
    parent = _rows(ds, parent_table)

    # invent 2-3 purged keys shaped like real ones, then retarget ~1.5% of
    # child rows (min 4) at them
    sample_key = parent[0][parent_key]
    prefix = sample_key.rstrip("0123456789")
    purged = [f"{prefix}{rng.randint(100, 899)}X{i}" for i in range(rng.randint(2, 3))]
    n = max(4, len(child) * 15 // 1000)
    for i, row in enumerate(rng.sample(child, n)):
        row[fk] = purged[i % len(purged)]
    issue.signature.update({"orphan_keys": sorted(set(purged)), "row_count": n})


def verify_orphan_child_fk(ds: Dataset, issue: PlantedIssue) -> Problems:
    child = _rows(ds, issue.table)
    fk = issue.column or "sku"
    parent = _rows(ds, issue.signature["parent_table"])
    parent_keys = {r[issue.signature["parent_key"]] for r in parent}
    orphans = {r[fk] for r in child} - parent_keys
    want = set(issue.signature["orphan_keys"])
    problems = []
    if orphans != want:
        problems.append(f"{issue.dq_id}: orphan keys {sorted(orphans)} != planted {sorted(want)}")
    n = sum(1 for r in child if r[fk] in want)
    if n != issue.signature["row_count"]:
        problems.append(f"{issue.dq_id}: {n} orphan rows != planted {issue.signature['row_count']}")
    return problems


# --- stale_reference ---------------------------------------------------------
# An entity appears in event/snapshot tables but is missing from its master.
# signature: entity_key (chosen), master_table, master_key, fact_tables.


def plant_stale_reference(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    master = _rows(ds, issue.signature["master_table"])
    key_col = issue.signature["master_key"]
    # remove the LAST entity from the master (the "newest one, list is stale")
    victim = master[-1][key_col]
    ds[issue.signature["master_table"]] = [r for r in master if r[key_col] != victim]
    # guarantee it actually appears in every fact table (>=3 rows each)
    for fact_table, fact_col in issue.signature["fact_tables"]:
        rows = _rows(ds, fact_table)
        present = [r for r in rows if r[fact_col] == victim]
        need = 3 - len(present)
        if need > 0:
            for row in rng.sample([r for r in rows if r[fact_col] != victim], need):
                row[fact_col] = victim
    issue.signature["entity_key"] = victim


def verify_stale_reference(ds: Dataset, issue: PlantedIssue) -> Problems:
    victim = issue.signature["entity_key"]
    master = _rows(ds, issue.signature["master_table"])
    problems = []
    if any(r[issue.signature["master_key"]] == victim for r in master):
        problems.append(f"{issue.dq_id}: {victim} still present in master")
    for fact_table, fact_col in issue.signature["fact_tables"]:
        n = sum(1 for r in _rows(ds, fact_table) if r[fact_col] == victim)
        if n < 3:
            problems.append(f"{issue.dq_id}: {victim} has {n} rows in {fact_table} (<3)")
    return problems


# --- duplicate_natural_key ----------------------------------------------------
# Duplicate rows for the same business key with a differing attribute.
# signature: key_column, diff_column, dup_count.


def plant_duplicate_natural_key(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    rows = _rows(ds, issue.table)
    key_col = issue.signature["key_column"]
    diff_col = issue.signature["diff_column"]
    count = issue.signature.get("dup_count", 3)
    victims = rng.sample(rows, count)
    dup_keys = []
    for row in victims:
        stale = dict(row)
        # stale row: older stamp + a shifted attribute value
        val = stale.get(diff_col)
        try:
            stale[diff_col] = f"{float(val) * 0.85:.2f}"
        except (TypeError, ValueError):
            stale[diff_col] = f"{val} (old)"
        if "updated_at" in stale:
            stale["updated_at"] = issue.signature.get("stale_stamp", "2026-01-15")
        rows.insert(rng.randrange(len(rows)), stale)  # non-adjacent on purpose
        dup_keys.append(row[key_col])
    issue.signature["dup_keys"] = sorted(dup_keys)


def verify_duplicate_natural_key(ds: Dataset, issue: PlantedIssue) -> Problems:
    rows = _rows(ds, issue.table)
    key_col = issue.signature["key_column"]
    keys = [r[key_col] for r in rows]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    want = issue.signature["dup_keys"]
    if dupes != want:
        return [f"{issue.dq_id}: duplicate keys {dupes} != planted {want}"]
    return []


# --- null_rate ----------------------------------------------------------------
# A column is blanked on a share of rows (optionally scoped by a predicate
# column=value). signature: rate (0-1), scope_column/scope_value optional.


def plant_null_rate(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    rows = _rows(ds, issue.table)
    col = issue.column
    scope_col = issue.signature.get("scope_column")
    scope_val = issue.signature.get("scope_value")
    pool = [r for r in rows if scope_col is None or r[scope_col] == scope_val]
    n = round(len(pool) * issue.signature.get("rate", 0.4))
    for row in rng.sample(pool, n):
        row[col] = ""
    issue.signature["blank_count"] = n
    issue.signature["pool_count"] = len(pool)


def verify_null_rate(ds: Dataset, issue: PlantedIssue) -> Problems:
    rows = _rows(ds, issue.table)
    scope_col = issue.signature.get("scope_column")
    scope_val = issue.signature.get("scope_value")
    pool = [r for r in rows if scope_col is None or r[scope_col] == scope_val]
    blank = sum(1 for r in pool if r[issue.column] == "")
    want = issue.signature["blank_count"]
    if blank < want:  # >= because other planting may blank more, never fewer
        return [f"{issue.dq_id}: {blank} blank {issue.column} < planted {want}"]
    return []


# --- sparse_column (a null_rate with a high default) ---------------------------


def plant_sparse_column(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    issue.signature.setdefault("rate", 0.75)
    plant_null_rate(ds, issue, rng)


# --- negative_values ------------------------------------------------------------
# A measure goes negative for ONE scoped entity (uncorrected adjustments).
# signature: scope_column, scope_value (entity key), min_rows.


def plant_negative_values(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    rows = _rows(ds, issue.table)
    col = issue.column
    scope_col = issue.signature["scope_column"]
    scope_val = issue.signature["scope_value"]
    pool = [r for r in rows if r[scope_col] == scope_val and r[col] != ""]
    n = max(issue.signature.get("min_rows", 8), len(pool) // 10)
    n = min(n, len(pool))
    for row in rng.sample(pool, n):
        row[col] = str(-rng.randint(1, 4))
    issue.signature["negative_count"] = n


def verify_negative_values(ds: Dataset, issue: PlantedIssue) -> Problems:
    rows = _rows(ds, issue.table)
    col, scope_col = issue.column, issue.signature["scope_column"]
    neg = [r for r in rows if r[col] not in ("",) and int(r[col]) < 0]
    problems = []
    outside = {r[scope_col] for r in neg} - {issue.signature["scope_value"]}
    if outside:
        problems.append(f"{issue.dq_id}: negatives leaked outside scope: {sorted(outside)}")
    if len(neg) < issue.signature["negative_count"]:
        problems.append(f"{issue.dq_id}: {len(neg)} negative rows < planted "
                        f"{issue.signature['negative_count']}")
    return problems


# --- missing_partition -----------------------------------------------------------
# One entity-day of a snapshot table is blanked (failed job).
# signature: scope_column, date_column; picks entity+date at plant time.


def plant_missing_partition(ds: Dataset, issue: PlantedIssue, rng: random.Random) -> None:
    rows = _rows(ds, issue.table)
    col = issue.column
    scope_col = issue.signature["scope_column"]
    date_col = issue.signature["date_column"]
    entities = sorted({r[scope_col] for r in rows})
    dates = sorted({r[date_col] for r in rows})
    victim_e = entities[len(entities) // 2]
    victim_d = dates[len(dates) // 2]
    n = 0
    for r in rows:
        if r[scope_col] == victim_e and r[date_col] == victim_d:
            r[col] = ""
            n += 1
    issue.signature.update({"scope_value": victim_e, "date_value": victim_d, "blank_count": n})


def verify_missing_partition(ds: Dataset, issue: PlantedIssue) -> Problems:
    rows = _rows(ds, issue.table)
    col = issue.column
    scope_col = issue.signature["scope_column"]
    date_col = issue.signature["date_column"]
    blanks = [r for r in rows if r[col] == ""]
    keyset = {(r[scope_col], r[date_col]) for r in blanks}
    want = {(issue.signature["scope_value"], issue.signature["date_value"])}
    if keyset != want:
        return [f"{issue.dq_id}: blank partitions {sorted(keyset)} != planted {sorted(want)}"]
    if len(blanks) != issue.signature["blank_count"]:
        return [f"{issue.dq_id}: {len(blanks)} blank rows != planted {issue.signature['blank_count']}"]
    return []


# ---------------------------------------------------------------------------

Planter = Callable[[Dataset, PlantedIssue, random.Random], None]
Verifier = Callable[[Dataset, PlantedIssue], Problems]

PLANTERS: dict[str, Planter] = {
    "orphan_child_fk": plant_orphan_child_fk,
    "stale_reference": plant_stale_reference,
    "duplicate_natural_key": plant_duplicate_natural_key,
    "null_rate": plant_null_rate,
    "sparse_column": plant_sparse_column,
    "negative_values": plant_negative_values,
    "missing_partition": plant_missing_partition,
}

VERIFIERS: dict[str, Verifier] = {
    "orphan_child_fk": verify_orphan_child_fk,
    "stale_reference": verify_stale_reference,
    "duplicate_natural_key": verify_duplicate_natural_key,
    "null_rate": verify_null_rate,
    "sparse_column": verify_null_rate,
    "negative_values": verify_negative_values,
    "missing_partition": verify_missing_partition,
}


def plant_all(ds: Dataset, issues: list[PlantedIssue], seed: int) -> None:
    """Plant every issue (deterministic order: by dq_id), filling signatures."""
    for issue in sorted(issues, key=lambda i: i.dq_id):
        PLANTERS[issue.kind](ds, issue, random.Random(f"{seed}:{issue.dq_id}"))


def verify_all(ds: Dataset, issues: list[PlantedIssue]) -> Problems:
    problems: Problems = []
    for issue in issues:
        problems.extend(VERIFIERS[issue.kind](ds, issue))
    return problems
