# Kingsway source-data dictionary

Client-supplied extracts from the four in-scope source systems (see
`load-manifest.md` for the Fabric bronze landing targets). All files are CSV
with a header row, CRLF line endings, dates as `YYYY-MM-DD`, timestamps as
`YYYY-MM-DD HH:MM:SS` (UK local time), and money as decimal pounds.

These are **trimmed extracts** for the fixture — production volumes are in the
intake questionnaire (§4). Regenerate deterministically with
`python generate_source_data.py`.

---

## Source system: `pos` — Vista POS + web checkout (order store)

Vista Retail POS in stores; the web checkout writes into the same order store.
Nightly extract, changes detected via modified-date. **PII: yes (customers).**

### `pos/orders.csv` — one row per order (basket)

| column | type | key | notes |
|---|---|---|---|
| order_id | string | **PK** | `O-nnnnnn` |
| order_datetime | timestamp | | till / checkout time, UK local |
| store_id | string | FK → `store_master.stores.store_id` | `WEB` for online orders. ⚠ contains `ST-0011` which is missing from the store master (DQ-004) |
| channel | string | | `store` \| `online` |
| customer_id | string | FK → `pos.customers.customer_id`, nullable | ⚠ empty on guest checkouts and non-loyalty till sales (DQ-001) |
| payment_method | string | | card / cash / paypal / giftcard |
| order_status | string | | `completed` in this extract |

### `pos/order_lines.csv` — one row per order line

| column | type | key | notes |
|---|---|---|---|
| order_line_id | string | **PK** | `L-nnnnnn` |
| order_id | string | FK → `orders.order_id` | |
| sku | string | FK → `product_master.products.sku` | ⚠ clearance lines reference discontinued SKUs absent from the product master (DQ-003) |
| quantity | int | | negative on return/exchange lines (POS convention) |
| unit_price | decimal | | **inc VAT (20%)** — as charged at the till. Net revenue is ex-VAT (decision D-0001) |
| line_discount | decimal | | promo markdown, inc VAT (mid-season sale: 20% off Womenswear 12–22 Jun) |
| line_total | decimal | | `quantity × unit_price − line_discount`, inc VAT |

### `pos/customers.csv` — one row per registered customer

| column | type | key | notes |
|---|---|---|---|
| customer_id | string | **PK** | `CU-nnnnn` |
| first_name / last_name | string | | PII |
| email | string | | PII |
| postcode | string | | PII (outward + inward) |
| loyalty_id | string | | ⚠ ~75% empty — loyalty relaunch stalled (DQ-006) |
| marketing_opt_in | string | | Y/N |
| created_at | date | | registration date |

---

## Source system: `product_master` — Merlin PIM

Weekly **full reload** from Merlin (SQL Server). No PII.

### `product_master/products.csv` — one row per SKU *(should be)*

| column | type | key | notes |
|---|---|---|---|
| sku | string | **natural key** | `KW-nnnn`. ⚠ 3 SKUs appear twice — Feb supplier-feed re-import left stale rows behind (DQ-002): KW-1017, KW-1042, KW-1058, distinguishable by `updated_at` |
| product_name | string | | |
| category_id | string | FK → `categories.category_id` | |
| supplier | string | | |
| unit_cost | decimal | | **ex VAT** (mixed VAT bases across columns are deliberate — see D-0001) |
| list_price | decimal | | RRP **inc VAT** (consumer price points, .99-heavy). Prices change mid-season (uplift effective 2026-06-10) — history must be kept downstream (SCD2 on d_product) |
| status | string | | `active`. Discontinued SKUs are **purged** from Merlin, hence DQ-003 |
| updated_at | date | | Merlin last-modified |

### `product_master/categories.csv` — one row per category

| column | type | key |
|---|---|---|
| category_id | string | **PK** (`C-nn`) |
| category_name | string | |
| department | string | Womenswear / Menswear / Kidswear / Home / Beauty |

---

## Source system: `store_master` — Property team store list

SharePoint list maintained by Property; exported ad hoc. **Known stale** —
new stores appear in trading systems before the list is updated (DQ-004:
`ST-0011` Croydon Centrale, opened 2026-06-05, is absent here).

### `store_master/stores.csv` — one row per store

| column | type | key | notes |
|---|---|---|---|
| store_id | string | **PK** | `ST-nnnn`; `WEB` = online virtual store |
| store_name | string | | |
| region | string | | London / North West / Midlands / … / National |
| format | string | | flagship / high-street / retail-park / outlet / online |
| open_date | date | | drives like-for-like eligibility (52-week rule, D-0003). ST-0010 York Outlet opened 2025-09-15 → LFL-excluded |

---

## Source system: `inventory` — StockRoom WMS

Nightly snapshot at ~02:00: `qty_on_hand` reflects the **end of the previous
trading day** (clarified in Tom Gallagher's email, 2026-06-24). No PII.

### `inventory/stock_daily.csv` — one row per store × SKU × day (periodic snapshot)

| column | type | key | notes |
|---|---|---|---|
| snapshot_date | date | **grain** | 2026-06-15 → 2026-06-28 in this extract |
| store_id | string | **grain**, FK → stores | includes `ST-0011` (not yet in store master) |
| sku | string | **grain**, FK → products | 18 ranged SKUs in this extract |
| qty_on_hand | int, nullable | | ⚠ negative at ST-0006 Glasgow (uncorrected shrinkage adjustments, DQ-005a); ⚠ empty for ST-0004 Leeds on 2026-06-21 (failed snapshot job, DQ-005b); `0` = stockout |

### `inventory/stock_receipts.csv` — one row per goods-in line

| column | type | key | notes |
|---|---|---|---|
| receipt_id | string | **PK** | `R-nnnnn` |
| store_id | string | FK → stores | |
| sku | string | FK → products | |
| receipt_date | date | | deliveries land Mon & Thu |
| qty_received | int | | |
| po_number | string | | `PO-26nnnn` |
| supplier_ref | string | | supplier name (free text) |

---

## Cross-system relationships

```
customers ──< orders ──< order_lines >── products >── categories
                │                            │
                └────────── stores ──────────┤
                              │              │
              stock_receipts >┤              │
              stock_daily    >┴──────────────┘   (store × sku × day)
```

Conformed entities across the two data products: **store** and **product**
(same natural keys `store_id` / `sku` on both the sales and inventory side).
