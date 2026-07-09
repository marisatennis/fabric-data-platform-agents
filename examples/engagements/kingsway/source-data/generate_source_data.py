"""Deterministic generator for the Kingsway retail source-data extracts.

Regenerates every CSV under this directory from a fixed seed, so the fixture
is reproducible and the planted data-quality issues are explicit in code
(see PLANTED-* markers and planted-dq-issues.md). Stdlib only — run with:

    python examples/engagements/kingsway/source-data/generate_source_data.py

Scenario constants (stores, SKUs, promo window, planted issues) are shared
ground truth with ../discovery-inputs/ and ../expected/ — if you change them
here, the transcripts/emails/golden catalogue must change too.
"""

from __future__ import annotations

import csv
import random
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
RNG = random.Random(20260609)  # fixed seed — do not change casually

VAT_RATE = 1.20  # POS unit_price is inc-VAT; net revenue is ex-VAT (see D-0001)

# ---------------------------------------------------------------------------
# Store estate.
# stores.csv (store_master extract, maintained by Property on SharePoint) is
# STALE: ST-0011 Croydon Centrale opened 2026-06-05 and trades in POS +
# inventory, but is missing from the extract. PLANTED-DQ-004 (orphan store).
# ---------------------------------------------------------------------------

STORES = [
    # store_id, name, region, format, open_date, in_store_master
    ("ST-0001", "Kingsway Oxford Street", "London", "flagship", "2009-03-12", True),
    ("ST-0002", "Kingsway Manchester Arndale", "North West", "high-street", "2011-09-01", True),
    ("ST-0003", "Kingsway Birmingham Bullring", "Midlands", "high-street", "2012-05-14", True),
    ("ST-0004", "Kingsway Leeds Trinity", "Yorkshire & North East", "high-street", "2013-10-02", True),
    ("ST-0005", "Kingsway Bristol Cribbs", "South West", "retail-park", "2015-04-20", True),
    ("ST-0006", "Kingsway Glasgow Buchanan", "Scotland", "high-street", "2014-07-30", True),
    ("ST-0007", "Kingsway Cardiff St Davids", "Wales", "high-street", "2016-02-11", True),
    ("ST-0008", "Kingsway Nottingham Victoria", "Midlands", "high-street", "2018-08-23", True),
    ("ST-0009", "Kingsway Reading Oracle", "South East", "high-street", "2019-11-05", True),
    ("ST-0010", "Kingsway York Outlet", "Yorkshire & North East", "outlet", "2025-09-15", True),
    ("WEB", "Kingsway Online", "National", "online", "2010-06-01", True),
    # PLANTED-DQ-004: trades from 2026-06-06 but absent from store_master
    ("ST-0011", "Kingsway Croydon Centrale", "London", "high-street", "2026-06-05", False),
]
PHYSICAL_STORES = [s[0] for s in STORES if s[0] not in ("WEB",)]

# ---------------------------------------------------------------------------
# Categories (Merlin PIM hierarchy: department > category)
# ---------------------------------------------------------------------------

CATEGORIES = [
    ("C-01", "Women's Tops", "Womenswear"),
    ("C-02", "Women's Dresses", "Womenswear"),
    ("C-03", "Men's Shirts", "Menswear"),
    ("C-04", "Men's Denim", "Menswear"),
    ("C-05", "Kids' Outerwear", "Kidswear"),
    ("C-06", "Home Textiles", "Home"),
    ("C-07", "Kitchen & Dining", "Home"),
    ("C-08", "Fragrance", "Beauty"),
    ("C-09", "Skincare", "Beauty"),
    ("C-10", "Accessories", "Womenswear"),
]
WOMENSWEAR_CATS = {"C-01", "C-02", "C-10"}  # mid-season-sale scope

SUPPLIERS = [
    "Albion Textiles Ltd", "Northgate Apparel", "Casa Living BV",
    "Fragrance House UK", "Derwent Kidswear", "Solent Home Ltd",
]

# Consumer price points per category, inc VAT (.99-heavy like real UK retail).
# Merlin's list_price carries the RRP inc VAT; unit_cost is ex VAT.
PRICE_BANDS = {
    "C-01": [7.99, 9.99, 12.99, 14.99, 16.99, 19.99],
    "C-02": [19.99, 24.99, 29.99, 34.99, 39.99, 45.00],
    "C-03": [14.99, 19.99, 24.99, 29.99],
    "C-04": [29.99, 34.99, 39.99, 49.99],
    "C-05": [19.99, 24.99, 29.99, 34.99],
    "C-06": [12.99, 16.99, 24.99, 34.99, 49.99],
    "C-07": [19.99, 29.99, 49.99, 69.99, 89.99],
    "C-08": [29.99, 39.99, 49.99, 59.99, 79.99],
    "C-09": [9.99, 14.99, 19.99, 24.99],
    "C-10": [9.99, 12.99, 19.99, 24.99, 29.99],
}

# Trading-week shape (Sat busiest, Sun strong, midweek flat) and till-hour
# shape (lunch + after-work peaks) — flat distributions read as fake.
WEEKDAY_FACTOR = {0: 1.0, 1: 0.9, 2: 0.9, 3: 1.0, 4: 1.2, 5: 1.7, 6: 1.3}
HOURS = list(range(9, 21))
HOUR_WEIGHTS = [2, 3, 4, 6, 7, 6, 4, 4, 5, 6, 5, 3]

# Store trading weights — the flagship dominates, the outlet trails.
STORE_WEIGHTS = {
    "ST-0001": 3.0, "ST-0002": 1.4, "ST-0003": 1.3, "ST-0004": 1.2,
    "ST-0005": 1.2, "ST-0006": 1.1, "ST-0007": 1.0, "ST-0008": 0.9,
    "ST-0009": 1.0, "ST-0010": 0.7, "ST-0011": 0.8,
}

ADJ = ["Classic", "Everyday", "Luxe", "Essential", "Heritage", "Modern",
       "Signature", "Soft-Touch", "Relaxed", "Tailored"]
NOUN = {
    "C-01": ["Crew Tee", "Linen Blouse", "Ribbed Vest", "Satin Shirt"],
    "C-02": ["Midi Dress", "Wrap Dress", "Shirt Dress", "Slip Dress"],
    "C-03": ["Oxford Shirt", "Flannel Shirt", "Grandad Shirt"],
    "C-04": ["Slim Jean", "Straight Jean", "Denim Jacket"],
    "C-05": ["Puffer Coat", "Rain Mac", "Fleece Gilet"],
    "C-06": ["Duvet Set", "Throw", "Cushion Pair", "Bath Sheet"],
    "C-07": ["Stoneware Set", "Cast Pan", "Glassware Set"],
    "C-08": ["Eau de Parfum 50ml", "Candle 220g", "Diffuser"],
    "C-09": ["Day Cream", "Serum 30ml", "Cleansing Balm"],
    "C-10": ["Leather Belt", "Wool Scarf", "Tote Bag"],
}

# PLANTED-DQ-002: these SKUs appear TWICE in products.csv — the February
# supplier-feed re-import left the old row behind when prices changed.
# Names/suppliers are pinned: the transcripts talk about these products
# ("The Everyday Wrap Dress, ten-forty-two", "Northgate can't restock it").
DUPLICATE_SKUS = {"KW-1017", "KW-1042", "KW-1058"}
PINNED_PRODUCTS = {
    "KW-1017": ("Heritage Cast Pan", "Casa Living BV"),
    "KW-1042": ("Everyday Wrap Dress", "Northgate Apparel"),
    "KW-1058": ("Classic Eau de Parfum 50ml", "Fragrance House UK"),
}

# PLANTED-DQ-003: discontinued SKUs purged from Merlin but still selling
# through clearance in POS — order_lines reference them, products.csv lacks
# them. (list_price inc VAT, unit_cost ex VAT, same as live products.)
DISCONTINUED_SKUS = [
    ("KW-0817", "Heritage Check Scarf", "C-10", 7.40, 19.99),
    ("KW-0823", "Everyday Jersey Dress", "C-02", 9.10, 24.99),
    ("KW-0844", "Classic Stoneware Mug Set", "C-07", 5.25, 16.99),
]

# Mid-season sale: 20% off Womenswear (C-01, C-02, C-10), 12–22 June 2026.
PROMO_START, PROMO_END = date(2026, 6, 12), date(2026, 6, 22)
PROMO_PCT = 0.20

# Merlin price uplift effective 2026-06-10 for the duplicated SKUs (the price
# change that motivates SCD2 on d_product — old + new rows both in the file).
PRICE_CHANGE_DATE = date(2026, 6, 10)

ORDER_START, ORDER_END = date(2026, 5, 18), date(2026, 6, 28)
SNAP_START, SNAP_END = date(2026, 6, 15), date(2026, 6, 28)
CROYDON_OPEN = date(2026, 6, 6)

# PLANTED-DQ-005a: shrinkage adjustments posted as negative on-hand at Glasgow.
NEG_QTY_STORE = "ST-0006"
# PLANTED-DQ-005b: overnight snapshot job failed for Leeds on 21 June — the
# rows landed with an empty qty_on_hand.
NULL_SNAP_STORE, NULL_SNAP_DATE = "ST-0004", date(2026, 6, 21)

FIRST = ["Sophie", "Oliver", "Amelia", "Harry", "Isla", "George", "Ava", "Noah",
         "Emily", "Jack", "Grace", "Leo", "Freya", "Oscar", "Poppy", "Arthur",
         "Charlotte", "Muhammad", "Daisy", "Alfie", "Aisha", "Callum", "Niamh",
         "Ewan", "Megan", "Dylan", "Hannah", "Ross", "Bethan", "Owen"]
LAST = ["Smith", "Jones", "Taylor", "Brown", "Williams", "Wilson", "Johnson",
        "Davies", "Robinson", "Wright", "Thompson", "Evans", "Walker", "White",
        "Hughes", "Green", "Hall", "Wood", "Harris", "Martin", "Khan", "Clarke",
        "Patel", "Lewis", "James", "Murray", "Fraser", "MacLeod", "Price", "Rees"]
POSTCODE_AREAS = ["SW1A", "M1", "B2", "LS1", "BS8", "G1", "CF10", "NG1", "RG1",
                  "YO1", "CR0", "E14", "N1", "SE10", "L3", "NE1", "EH2", "OX1"]


def d2s(d: date) -> str:
    return d.isoformat()


def money(x: float) -> str:
    return f"{x:.2f}"


# ---------------------------------------------------------------------------
# products / categories
# ---------------------------------------------------------------------------

def build_products():
    products = []  # current, live view (one dict per active SKU)
    sku_num = 1001
    cat_cycle = [c[0] for c in CATEGORIES]
    for i in range(60):
        cat = cat_cycle[i % len(cat_cycle)]
        sku = f"KW-{sku_num}"
        sku_num += 1
        name = f"{RNG.choice(ADJ)} {RNG.choice(NOUN[cat])}"
        supplier = RNG.choice(SUPPLIERS)
        if sku in PINNED_PRODUCTS:
            name, supplier = PINNED_PRODUCTS[sku]
        band = PRICE_BANDS[cat]
        if sku in DUPLICATE_SKUS:
            # pin repriced SKUs to a mid-band point so the June uplift can
            # step to the next real price point (see below)
            band_i = max(0, len(band) // 2 - 1)
        else:
            band_i = RNG.randrange(len(band))
        list_price = band[band_i]  # RRP inc VAT — .99-heavy consumer points
        margin_pct = RNG.uniform(0.42, 0.68)
        unit_cost = round((list_price / VAT_RATE) * (1 - margin_pct), 2)  # ex VAT
        products.append({
            "sku": sku, "product_name": name, "category_id": cat,
            "supplier": supplier, "unit_cost": unit_cost,
            "list_price": list_price, "status": "active",
            "updated_at": "2026-02-03",
        })

    rows = []
    for p in products:
        if p["sku"] in DUPLICATE_SKUS:
            # PLANTED-DQ-002 + SCD2 driver: old row (Feb import) kept alongside
            # the repriced June row. Natural key `sku` is duplicated. The new
            # price is the next real point in the category band.
            band = PRICE_BANDS[p["category_id"]]
            old = dict(p)
            new = dict(p)
            new["list_price"] = band[band.index(p["list_price"]) + 1]
            new["updated_at"] = d2s(PRICE_CHANGE_DATE)
            rows.append(old)
            rows.append(new)
            # live lookup uses the new price after the change date
            p["new_list_price"] = new["list_price"]
        else:
            rows.append(dict(p))
    RNG.shuffle(rows)  # dupes are not adjacent — profiling must find them
    return products, rows


def write_products(rows):
    out = HERE / "product_master" / "products.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sku", "product_name", "category_id", "supplier",
                    "unit_cost", "list_price", "status", "updated_at"])
        for r in rows:
            w.writerow([r["sku"], r["product_name"], r["category_id"],
                        r["supplier"], money(r["unit_cost"]),
                        money(r["list_price"]), r["status"], r["updated_at"]])


def write_categories():
    out = HERE / "product_master" / "categories.csv"
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["category_id", "category_name", "department"])
        w.writerows(CATEGORIES)


# ---------------------------------------------------------------------------
# stores
# ---------------------------------------------------------------------------

def write_stores():
    out = HERE / "store_master" / "stores.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["store_id", "store_name", "region", "format", "open_date"])
        for sid, name, region, fmt, opened, in_master in STORES:
            if in_master:  # ST-0011 deliberately absent (PLANTED-DQ-004)
                w.writerow([sid, name, region, fmt, opened])


# ---------------------------------------------------------------------------
# customers
# ---------------------------------------------------------------------------

def build_customers():
    customers = []
    for i in range(120):
        first, last = RNG.choice(FIRST), RNG.choice(LAST)
        cid = f"CU-{10001 + i}"
        email = f"{first.lower()}.{last.lower()}{RNG.randint(1, 99)}@example.com"
        # PLANTED-DQ-006: loyalty relaunch stalled — ~15% populated only.
        loyalty = f"LOY-{RNG.randint(40000, 99999)}" if RNG.random() < 0.15 else ""
        created = ORDER_START - timedelta(days=RNG.randint(30, 1500))
        customers.append({
            "customer_id": cid, "first_name": first, "last_name": last,
            "email": email,
            "postcode": f"{RNG.choice(POSTCODE_AREAS)} {RNG.randint(1,9)}{chr(RNG.randint(65,90))}{chr(RNG.randint(65,90))}",
            "loyalty_id": loyalty,
            "marketing_opt_in": RNG.choice(["Y", "Y", "N"]),
            "created_at": d2s(created),
        })
    return customers


def write_customers(customers):
    out = HERE / "pos" / "customers.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(customers[0].keys()))
        w.writeheader()
        w.writerows(customers)


# ---------------------------------------------------------------------------
# orders + order_lines
# ---------------------------------------------------------------------------

def price_on(p, day: date) -> float:
    """Till price in effect on `day` (inc VAT) — reflects the June uplift."""
    if "new_list_price" in p and day >= PRICE_CHANGE_DATE:
        return p["new_list_price"]
    return p["list_price"]


def build_orders(products, customers):
    by_sku = {p["sku"]: p for p in products}
    disc_by_sku = {s[0]: {"sku": s[0], "product_name": s[1], "category_id": s[2],
                          "unit_cost": s[3], "list_price": s[4]}
                   for s in DISCONTINUED_SKUS}
    orders, lines = [], []
    oid, lid = 100001, 500001
    n_days = (ORDER_END - ORDER_START).days + 1

    by_cat = {}
    for p in products:
        by_cat.setdefault(p["category_id"], []).append(p)

    for day_i in range(n_days):
        day = ORDER_START + timedelta(days=day_i)
        promo = PROMO_START <= day <= PROMO_END
        base = RNG.randint(4, 7) + (2 if promo else 0)
        n_orders = max(2, round(base * WEEKDAY_FACTOR[day.weekday()]))
        for _ in range(n_orders):
            channel = "online" if RNG.random() < 0.40 else "store"
            if channel == "online":
                store = "WEB"
            else:
                pool = PHYSICAL_STORES if day >= CROYDON_OPEN else \
                    [s for s in PHYSICAL_STORES if s != "ST-0011"]
                store = RNG.choices(pool, weights=[STORE_WEIGHTS[s] for s in pool])[0]
            # PLANTED-DQ-001: guest checkout → no customer on ~40% of online
            # orders; in-store only captures a customer on a loyalty scan.
            if channel == "online":
                cust = "" if RNG.random() < 0.40 else RNG.choice(customers)["customer_id"]
            else:
                cust = RNG.choice(customers)["customer_id"] if RNG.random() < 0.25 else ""
            ts = datetime.combine(day, datetime.min.time()) + timedelta(
                hours=RNG.choices(HOURS, weights=HOUR_WEIGHTS)[0],
                minutes=RNG.randint(0, 59), seconds=RNG.randint(0, 59))
            order_id = f"O-{oid}"
            oid += 1

            # baskets have department affinity — most lines come from one
            # "mission" category, not a uniform draw across the whole estate
            primary_cat = RNG.choice(list(by_cat))
            n_lines = RNG.choices([1, 2, 3, 4, 5], weights=[30, 30, 22, 12, 6])[0]
            order_lines_local = []
            for _l in range(n_lines):
                # PLANTED-DQ-003: ~1.3% of lines are clearance sales of
                # discontinued SKUs that no longer exist in product_master.
                if RNG.random() < 0.013:
                    p = RNG.choice(list(disc_by_sku.values()))
                    unit_price_inc = round(p["list_price"] * 0.5, 2)  # clearance
                else:
                    # KW-1042 is the season's bestseller (chronic stockouts,
                    # US-006); sales skew toward it
                    roll = RNG.random()
                    if roll < 0.08:
                        p = by_sku["KW-1042"]
                    elif roll < 0.13:
                        p = by_sku[RNG.choice(sorted(DUPLICATE_SKUS))]
                    elif roll < 0.75:
                        p = RNG.choice(by_cat[primary_cat])
                    else:
                        p = by_sku[RNG.choice(list(by_sku))]
                    unit_price_inc = price_on(p, day)  # till price, inc VAT
                qty = RNG.choices([1, 2, 3], weights=[70, 22, 8])[0]
                # negative-qty return/exchange lines (~1%): normal POS reality
                if RNG.random() < 0.01:
                    qty = -1
                gross = round(qty * unit_price_inc, 2)
                discount = 0.0
                if promo and p["category_id"] in WOMENSWEAR_CATS and qty > 0:
                    discount = round(gross * PROMO_PCT, 2)
                line_total = round(gross - discount, 2)
                order_lines_local.append({
                    "order_line_id": f"L-{lid}", "order_id": order_id,
                    "sku": p["sku"], "quantity": qty,
                    "unit_price": money(unit_price_inc),
                    "line_discount": money(discount),
                    "line_total": money(line_total),
                })
                lid += 1

            orders.append({
                "order_id": order_id,
                "order_datetime": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "store_id": store, "channel": channel, "customer_id": cust,
                "payment_method": RNG.choice(["card", "card", "card", "cash", "paypal", "giftcard"]),
                "order_status": "completed",
            })
            lines.extend(order_lines_local)

    # PLANTED-DQ-004 coverage guarantee: Croydon must actually trade — the
    # orphan store needs ≥5 orders after opening, whatever the weighted store
    # draw produced. Reassign late-window store-channel orders if short.
    croydon = [o for o in orders if o["store_id"] == "ST-0011"]
    if len(croydon) < 5:
        candidates = [o for o in orders
                      if o["channel"] == "store" and o["store_id"] not in ("ST-0011", "ST-0001")
                      and o["order_datetime"][:10] >= d2s(CROYDON_OPEN)]
        for o in candidates[:: max(1, len(candidates) // 5)][:5 - len(croydon)]:
            o["store_id"] = "ST-0011"

    # PLANTED-DQ-003 coverage guarantee: every discontinued SKU must appear in
    # at least 2 order lines, whatever the random draw above produced.
    for disc in disc_by_sku.values():
        have = sum(1 for ln in lines if ln["sku"] == disc["sku"])
        while have < 2:
            ln = lines[RNG.randrange(len(lines))]
            if ln["sku"] in disc_by_sku or int(ln["quantity"]) < 0:
                continue
            unit_price_inc = round(disc["list_price"] * 0.5, 2)  # inc VAT
            qty = int(ln["quantity"])
            ln.update({
                "sku": disc["sku"],
                "unit_price": money(unit_price_inc),
                "line_discount": money(0.0),
                "line_total": money(round(qty * unit_price_inc, 2)),
            })
            have += 1
    return orders, lines


def write_orders(orders, lines):
    with (HERE / "pos" / "orders.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(orders[0].keys()))
        w.writeheader()
        w.writerows(orders)
    with (HERE / "pos" / "order_lines.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(lines[0].keys()))
        w.writeheader()
        w.writerows(lines)


# ---------------------------------------------------------------------------
# inventory: stock_daily + stock_receipts
# ---------------------------------------------------------------------------

def build_inventory(products, lines_by_store_sku_day):
    # 18 "ranged" SKUs are snapshotted in the extract (StockRoom holds all,
    # the extract is trimmed for the fixture) — the 3 repriced bestsellers
    # are always in range
    ranged = [p["sku"] for p in products[:15]] + sorted(DUPLICATE_SKUS)
    stores = [s for s in PHYSICAL_STORES]  # includes ST-0011 (orphan vs master)
    snap_rows, receipt_rows = [], []
    rid = 70001
    # opening position per store×sku
    on_hand = {(st, sku): RNG.randint(4, 60) for st in stores for sku in ranged}
    # KW-1042 is the bestseller with chronic availability problems (US-006):
    # supplier can't restock, so it starts near-empty and gets no deliveries
    for st in stores:
        on_hand[(st, "KW-1042")] = RNG.randint(0, 4)
    # PLANTED-DQ-005a: Glasgow books shrinkage as raw negative adjustments on
    # these SKUs (low opening stock, daily pilferage, no zero-floor)
    # (sorted: set-iteration order is hash-randomized and would break determinism)
    glasgow_shrink_skus = {"KW-1003", "KW-1009", "KW-1017"}
    for sku in sorted(glasgow_shrink_skus):
        on_hand[(NEG_QTY_STORE, sku)] = RNG.randint(0, 3)

    n_days = (SNAP_END - SNAP_START).days + 1
    for day_i in range(n_days):
        day = SNAP_START + timedelta(days=day_i)
        for st in stores:
            if st == "ST-0011" and day < CROYDON_OPEN:
                continue
            # deliveries land Mon & Thu
            if day.weekday() in (0, 3):
                deliverable = [s for s in ranged if s != "KW-1042"
                               and not (st == NEG_QTY_STORE and s in glasgow_shrink_skus)]
                for sku in RNG.sample(deliverable, RNG.randint(3, 6)):
                    qty = RNG.choice([12, 18, 24, 36, 48])
                    on_hand[(st, sku)] += qty
                    receipt_rows.append({
                        "receipt_id": f"R-{rid}", "store_id": st, "sku": sku,
                        "receipt_date": d2s(day), "qty_received": qty,
                        "po_number": f"PO-26{RNG.randint(1000, 9999)}",
                        "supplier_ref": RNG.choice(SUPPLIERS),
                    })
                    rid += 1
            for sku in ranged:
                sold = lines_by_store_sku_day.get((st, sku, day), 0)
                shrink = 1 if RNG.random() < 0.03 else 0
                if st == NEG_QTY_STORE and sku in glasgow_shrink_skus:
                    shrink += RNG.choice([0, 1, 1, 2])  # PLANTED-DQ-005a
                on_hand[(st, sku)] = on_hand[(st, sku)] - sold - shrink
                qty = on_hand[(st, sku)]
                if qty < 0 and not (st == NEG_QTY_STORE):
                    qty = 0            # most stores floor at zero…
                    on_hand[(st, sku)] = 0
                # …but Glasgow posts uncorrected negative adjustments
                # (PLANTED-DQ-005a)
                qty_out = str(qty)
                if st == NULL_SNAP_STORE and day == NULL_SNAP_DATE:
                    qty_out = ""       # PLANTED-DQ-005b: failed snapshot job
                snap_rows.append({
                    "snapshot_date": d2s(day), "store_id": st, "sku": sku,
                    "qty_on_hand": qty_out,
                })
    return snap_rows, receipt_rows


def write_inventory(snap_rows, receipt_rows):
    out = HERE / "inventory"
    out.mkdir(parents=True, exist_ok=True)
    with (out / "stock_daily.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["snapshot_date", "store_id", "sku", "qty_on_hand"])
        w.writeheader()
        w.writerows(snap_rows)
    with (out / "stock_receipts.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["receipt_id", "store_id", "sku",
                                          "receipt_date", "qty_received",
                                          "po_number", "supplier_ref"])
        w.writeheader()
        w.writerows(receipt_rows)


# ---------------------------------------------------------------------------

def main() -> None:
    products, product_rows = build_products()
    write_products(product_rows)
    write_categories()
    write_stores()

    customers = build_customers()
    write_customers(customers)

    orders, lines = build_orders(products, customers)
    write_orders(orders, lines)

    # index units sold per store×sku×day to drive snapshot movement
    order_store = {o["order_id"]: (o["store_id"], o["order_datetime"][:10]) for o in orders}
    sold = {}
    for ln in lines:
        st, day_s = order_store[ln["order_id"]]
        key = (st, ln["sku"], date.fromisoformat(day_s))
        sold[key] = sold.get(key, 0) + int(ln["quantity"])
    snap_rows, receipt_rows = build_inventory(products, sold)
    write_inventory(snap_rows, receipt_rows)

    # summary for planted-dq-issues.md verification
    n_guest = sum(1 for o in orders if o["channel"] == "online" and not o["customer_id"])
    n_online = sum(1 for o in orders if o["channel"] == "online")
    n_nocust = sum(1 for o in orders if not o["customer_id"])
    skus_in_file = [r["sku"] for r in product_rows]
    dupes = sorted({s for s in skus_in_file if skus_in_file.count(s) > 1})
    orphan_lines = [ln for ln in lines if ln["sku"] not in set(skus_in_file)]
    croydon_orders = [o for o in orders if o["store_id"] == "ST-0011"]
    loyal = sum(1 for c in customers if c["loyalty_id"])
    neg_snaps = [r for r in snap_rows if r["qty_on_hand"] and int(r["qty_on_hand"]) < 0]
    null_snaps = [r for r in snap_rows if r["qty_on_hand"] == ""]
    zero_snaps = [r for r in snap_rows if r["qty_on_hand"] == "0"]
    neg_lines = [ln for ln in lines if int(ln["quantity"]) < 0]

    print(f"orders={len(orders)} lines={len(lines)} customers={len(customers)} "
          f"products_rows={len(product_rows)} snaps={len(snap_rows)} receipts={len(receipt_rows)}")
    print(f"DQ-001 guest online orders: {n_guest}/{n_online} "
          f"({100*n_guest/n_online:.0f}%); orders w/o customer overall: "
          f"{n_nocust}/{len(orders)} ({100*n_nocust/len(orders):.0f}%)")
    print(f"DQ-002 duplicate SKUs in products.csv: {dupes}")
    print(f"DQ-003 orphan order_lines (discontinued SKUs): {len(orphan_lines)} "
          f"lines over {sorted({l['sku'] for l in orphan_lines})}")
    print(f"DQ-004 orphan store ST-0011 orders: {len(croydon_orders)}")
    print(f"DQ-005 negative snaps: {len(neg_snaps)} (store {NEG_QTY_STORE}); "
          f"null snaps: {len(null_snaps)} ({NULL_SNAP_STORE} on {NULL_SNAP_DATE}); "
          f"zero-on-hand rows: {len(zero_snaps)}")
    print(f"DQ-006 loyalty_id populated: {loyal}/{len(customers)} "
          f"({100*loyal/len(customers):.0f}%)")
    print(f"info  negative-qty return lines: {len(neg_lines)}")


if __name__ == "__main__":
    main()
