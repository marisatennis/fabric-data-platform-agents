"""Deterministic source-data engine.

Emits every :class:`~.schemas.TableSpec` in the spec as rows, plants the DQ
issues from the menu, verifies them, and writes CSVs. Domain knowledge lives
in the *spec* (tables, columns, generators, grains) — this module only knows
generator kinds and the three relational shapes:

- ``reference``      — standalone master data
- ``event_header`` / ``event_line``  — a parent/child event stream over a
  date window with a weekday shape (weekends busier) and till-hour peaks
- ``snapshot``       — a periodic level per (entity × item × day), driven by
  a random walk plus replenishment on delivery days
- ``movement``       — goods-in style rows on delivery days

Realism defaults baked in (learned from the Kingsway realism pass): .99-heavy
price points, Saturday peaks, non-uniform actor weights. Determinism rule:
NEVER iterate a set — sorted() everything (a hash-seed dependency broke the
Kingsway generator once; not again).
"""

from __future__ import annotations

import csv
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from .dq_menu import Dataset, plant_all, verify_all
from .schemas import ColumnSpec, ScenarioSpec, TableSpec

WEEKDAY_FACTOR = {0: 1.0, 1: 0.9, 2: 0.9, 3: 1.0, 4: 1.2, 5: 1.7, 6: 1.3}
HOURS = list(range(9, 21))
HOUR_WEIGHTS = [2, 3, 4, 6, 7, 6, 4, 4, 5, 6, 5, 3]

FIRST = ["Sophie", "Oliver", "Amelia", "Harry", "Isla", "George", "Ava", "Noah",
         "Emily", "Jack", "Grace", "Leo", "Freya", "Oscar", "Poppy", "Arthur",
         "Charlotte", "Muhammad", "Daisy", "Alfie", "Aisha", "Callum", "Niamh",
         "Ewan", "Megan", "Dylan", "Hannah", "Ross", "Bethan", "Owen"]
LAST = ["Smith", "Jones", "Taylor", "Brown", "Williams", "Wilson", "Johnson",
        "Davies", "Robinson", "Wright", "Thompson", "Evans", "Walker", "White",
        "Hughes", "Green", "Hall", "Wood", "Harris", "Martin", "Khan", "Clarke",
        "Patel", "Lewis", "James", "Murray", "Fraser", "MacLeod", "Price", "Rees"]
PRICE_POINTS = [5.99, 7.99, 9.99, 12.99, 14.99, 16.99, 19.99, 24.99, 29.99,
                34.99, 39.99, 49.99, 59.99, 69.99, 79.99, 89.99]


class DataEngine:
    def __init__(self, spec: ScenarioSpec):
        self.spec = spec
        self.rng = random.Random(spec.brief.seed)
        self.dataset: Dataset = {}
        self._seq: dict[str, int] = {}

    # -- column generators --------------------------------------------------

    def _gen_value(self, col: ColumnSpec, ctx: dict) -> str:
        p = col.params
        kind = col.gen
        if kind == "id_seq":
            key = f"{ctx['table']}:{col.name}"
            self._seq[key] = self._seq.get(key, p.get("start", 100001)) + 1
            return f"{p.get('prefix', '')}{self._seq[key]}"
        if kind == "fk":
            table, column = p["target"].split(".")
            pool = ctx.get(f"fkpool:{table}.{column}")
            if pool is None:
                pool = sorted({r[column] for r in self.dataset[table]})
                ctx[f"fkpool:{table}.{column}"] = pool
            weights = ctx.get(f"fkweights:{table}.{column}")
            if weights:
                return self.rng.choices(pool, weights=[weights.get(k, 1.0) for k in pool])[0]
            return self.rng.choice(pool)
        if kind == "choice":
            return str(self.rng.choices(p["options"], weights=p.get("weights"))[0])
        if kind == "name":
            bank = p.get("bank")
            if bank == "person":
                return f"{self.rng.choice(FIRST)} {self.rng.choice(LAST)}"
            words = p.get("words", [["Item"]])
            return " ".join(self.rng.choice(w) for w in words)
        if kind == "money":
            pts = p.get("points") or [x for x in PRICE_POINTS
                                      if p.get("lo", 0) <= x <= p.get("hi", 999)]
            return f"{self.rng.choice(pts):.2f}"
        if kind == "int_qty":
            return str(self.rng.randint(p.get("lo", 1), p.get("hi", 5)))
        if kind == "date":
            lo = date.fromisoformat(p["lo"])
            hi = date.fromisoformat(p["hi"])
            return (lo + timedelta(days=self.rng.randint(0, (hi - lo).days))).isoformat()
        if kind == "email":
            base = ctx["row"].get(p.get("from_col", "name"), "user")
            slug = base.lower().replace(" ", ".")
            return f"{slug}{self.rng.randint(1, 99)}@example.com"
        if kind == "constant":
            return str(p.get("value", ""))
        if kind == "blank":
            return ""
        if kind in ("event_datetime", "parent_fk", "movement_date"):
            raise ValueError(
                f"structural generator {kind!r} on {ctx['table']}.{col.name} "
                "must be preset by its shape builder — check the table kind")
        raise ValueError(f"unknown generator {kind!r} on {ctx['table']}.{col.name}")

    def _fill_row(self, table: TableSpec, ctx: dict, preset: dict | None = None) -> dict:
        row: dict = dict(preset or {})
        ctx["row"] = row
        for col in table.columns:
            if col.name in row:
                continue
            row[col.name] = self._gen_value(col, ctx)
        return row

    # -- table shapes ---------------------------------------------------------

    def _build_reference(self, t: TableSpec) -> None:
        ctx = {"table": t.name}
        rows = [self._fill_row(t, ctx, preset) for preset in t.preset_rows]
        rows += [self._fill_row(t, ctx) for _ in range(max(0, t.rows - len(rows)))]
        self.dataset[t.name] = rows

    def _date_window(self, t: TableSpec) -> tuple[date, date]:
        lo = date.fromisoformat(t.grain[0]) if t.grain else self.spec.brief.start_date - timedelta(days=28)
        hi = date.fromisoformat(t.grain[1]) if len(t.grain) > 1 else self.spec.brief.start_date + timedelta(days=13)
        return lo, hi

    def _build_event_stream(self, header: TableSpec, line: TableSpec) -> None:
        ctx_h = {"table": header.name}
        ctx_l = {"table": line.name}
        lo, hi = self._date_window(header)
        n_days = (hi - lo).days + 1
        per_day = max(2, header.rows // n_days)
        headers: list[dict] = []
        lines: list[dict] = []
        # locate structural columns by generator kind
        dt_cols = [c.name for c in header.columns if c.gen == "event_datetime"]
        id_col = next(c.name for c in header.columns if c.gen == "id_seq")
        parent_fk = next(c.name for c in line.columns if c.gen == "parent_fk")

        for day_i in range(n_days):
            day = lo + timedelta(days=day_i)
            n = max(1, round(per_day * WEEKDAY_FACTOR[day.weekday()]
                             * self.rng.uniform(0.8, 1.2)))
            for _ in range(n):
                ts = datetime.combine(day, datetime.min.time()) + timedelta(
                    hours=self.rng.choices(HOURS, weights=HOUR_WEIGHTS)[0],
                    minutes=self.rng.randint(0, 59), seconds=self.rng.randint(0, 59))
                preset = {c: ts.strftime("%Y-%m-%d %H:%M:%S") for c in dt_cols}
                row = self._fill_row(header, ctx_h, preset)
                headers.append(row)
                n_lines = self.rng.choices([1, 2, 3, 4], weights=[35, 32, 21, 12])[0]
                for _l in range(n_lines):
                    lines.append(self._fill_row(line, ctx_l, {parent_fk: row[id_col]}))
        self.dataset[header.name] = headers
        self.dataset[line.name] = lines

    def _build_snapshot(self, t: TableSpec) -> None:
        entity_col, item_col, date_col, level_col = t.grain
        entity_src = next(c for c in t.columns if c.name == entity_col)
        item_src = next(c for c in t.columns if c.name == item_col)
        e_table, e_key = entity_src.params["target"].split(".")
        i_table, i_key = item_src.params["target"].split(".")
        entities = sorted({r[e_key] for r in self.dataset[e_table]})
        items = sorted({r[i_key] for r in self.dataset[i_table]})
        # `rows` on a snapshot spec caps the ranged item count (extract size)
        items = items[: (t.rows or 18)]
        lo = self.spec.brief.start_date
        hi = lo + timedelta(days=13)
        level = {(e, i): self.rng.randint(4, 60) for e in entities for i in items}
        rows: list[dict] = []
        day = lo
        while day <= hi:
            for e in entities:
                for i in items:
                    if day.weekday() in (0, 3) and self.rng.random() < 0.25:
                        level[(e, i)] += self.rng.choice([12, 18, 24, 36])
                    level[(e, i)] = max(0, level[(e, i)] - self.rng.choices(
                        [0, 1, 2, 3], weights=[55, 25, 13, 7])[0])
                    rows.append({date_col: day.isoformat(), entity_col: e,
                                 item_col: i, level_col: str(level[(e, i)])})
            day += timedelta(days=1)
        self.dataset[t.name] = rows

    def _build_movement(self, t: TableSpec) -> None:
        ctx = {"table": t.name}
        lo = self.spec.brief.start_date
        hi = lo + timedelta(days=13)
        rows: list[dict] = []
        date_col = next(c.name for c in t.columns if c.gen == "movement_date")
        day = lo
        while day <= hi:
            if day.weekday() in (0, 3):
                for _ in range(t.rows // 4 or 6):
                    rows.append(self._fill_row(t, ctx, {date_col: day.isoformat()}))
            day += timedelta(days=1)
        self.dataset[t.name] = rows

    # -- entry point ----------------------------------------------------------

    def build(self) -> Dataset:
        tables = {t.name: t for t in self.spec.tables}
        done: set[str] = set()
        for t in self.spec.tables:
            if t.name in done:
                continue
            if t.kind == "reference":
                self._build_reference(t)
                done.add(t.name)
            elif t.kind == "event_header":
                line = next(x for x in self.spec.tables
                            if x.kind == "event_line" and x.system == t.system)
                self._build_event_stream(t, line)
                done.update({t.name, line.name})
            elif t.kind == "event_line":
                continue  # built with its header
            elif t.kind == "snapshot":
                self._build_snapshot(t)
                done.add(t.name)
            elif t.kind == "movement":
                self._build_movement(t)
                done.add(t.name)
            else:
                raise ValueError(f"unknown table kind {t.kind!r}")
        _ = tables
        return self.dataset


def generate_source_data(spec: ScenarioSpec, out_dir: Path) -> list[str]:
    """Build the dataset, plant + verify DQ issues, write CSVs.

    Returns the list of planting problems (empty = good). CSVs are written
    even on problems so they can be inspected.
    """
    engine = DataEngine(spec)
    ds = engine.build()
    plant_all(ds, spec.planted, spec.brief.seed)
    problems = verify_all(ds, spec.planted)

    for t in spec.tables:
        rows = ds[t.name]
        sysdir = out_dir / "source-data" / t.system
        sysdir.mkdir(parents=True, exist_ok=True)
        cols = list(rows[0].keys()) if rows else [c.name for c in t.columns]
        with (sysdir / f"{t.name}.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
    return problems
