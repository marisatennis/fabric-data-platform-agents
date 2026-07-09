# Planted data-quality issues — ground truth

Every issue below is planted deterministically by `generate_source_data.py`
(look for `PLANTED-DQ-*` markers). The **source profiler must find all of
these**; the discovery inputs mention most of them conversationally, so the
catalogue should tie the stakeholder anecdote to the profiled evidence.
Counts below are for seed `20260609` (the committed CSVs).

| ID | source | issue | where | planted evidence | expected catalogue entry |
|---|---|---|---|---|---|
| DQ-001 | pos | Null `customer_id` on guest checkouts / non-loyalty till sales | `orders.csv` | 54 of 119 online orders (45%) have empty `customer_id`; 186 of 291 orders overall (64%) | high null-rate finding; drives the UNKNOWN-customer sentinel decision (D-0005) |
| DQ-002 | product_master | Duplicate natural key: 3 SKUs appear twice (Feb re-import left stale rows when prices changed 2026-06-10) | `products.csv` | `KW-1017` (29.99→49.99), `KW-1042` (29.99→34.99), `KW-1058` (39.99→49.99); RRPs are inc-VAT consumer price points; pairs differ on `list_price` + `updated_at`, non-adjacent rows | duplicate-NK finding; dedup rule "keep latest `updated_at`" on the product silver entity |
| DQ-003 | pos ↔ product_master | Orphan FK: order lines sell discontinued SKUs that Merlin has purged | `order_lines.csv` | 10 lines across `KW-0817`, `KW-0823`, `KW-0844` (clearance sales) — none of these SKUs exist in `products.csv` | orphan-FK finding; sentinel fallthrough on `FK_ProductID` in `f_sales_line` |
| DQ-004 | store_master ↔ pos/inventory | Orphan store: `ST-0011` Croydon Centrale (opened 2026-06-05) trades in POS and snapshots in StockRoom but is missing from the Property store list | `orders.csv` (5 orders), `stock_daily.csv` (rows from 06-06) vs `stores.csv` (11 rows, no ST-0011) | store list is an ad-hoc SharePoint export | orphan-FK finding, severity high (breaks store dimension completeness for BOTH data products) |
| DQ-005a | inventory | Negative `qty_on_hand` — Glasgow posts shrinkage as raw negative adjustments, no zero-floor | `stock_daily.csv` | 38 negative rows, all `ST-0006`, concentrated on `KW-1003`, `KW-1009`, `KW-1017` | domain-violation finding; feeds the shrinkage metric caveat |
| DQ-005b | inventory | Null `qty_on_hand` — overnight snapshot job failed for Leeds | `stock_daily.csv` | 18 empty-qty rows: `ST-0004` on `2026-06-21` (all 18 ranged SKUs) | completeness finding; days-of-cover must tolerate a missing snapshot day |
| DQ-006 | pos | `loyalty_id` mostly empty — loyalty relaunch stalled | `customers.csv` | 30 of 120 populated (25%) | sparseness finding; justifies deferring loyalty analytics to phase 2 (D-0004) |

## Legitimate quirks (NOT data-quality defects — agents should not flag as issues)

| what | where | why it's fine |
|---|---|---|
| Negative `quantity` (8 lines) | `order_lines.csv` | POS returns/exchanges convention — must flow into net revenue, not be "cleansed" |
| `qty_on_hand = 0` (90 rows, 87 of them `KW-1042`) | `stock_daily.csv` | genuine stockouts — this IS the signal for US-006 (KW-1042 Everyday Wrap Dress is out of stock ~56% of store-days — note Priya's "two days in three" is stakeholder exaggeration; the profiled figure wins) |
| consumer prices (`unit_price`, `list_price`) are inc VAT while `unit_cost` is ex VAT | pos + product_master | mixed VAT bases are how real retail systems work; net revenue = ex-VAT per D-0001 (divide POS money by 1.2) |
| `WEB` virtual store | `stores.csv` | how the client models online in the store master |
| Empty `customer_id` ≠ error on `store`-channel orders | `orders.csv` | anonymous till sales are normal; only the *online* guest rate is the DQ story |

## Cross-checks the eval harness can assert

- `orders.store_id ∖ stores.store_id = {ST-0011}`
- `order_lines.sku ∖ products.sku = {KW-0817, KW-0823, KW-0844}`
- `products.sku` duplicates = `{KW-1017, KW-1042, KW-1058}` (each ×2)
- `stock_daily.qty_on_hand < 0` ⇒ `store_id = ST-0006`
- `stock_daily.qty_on_hand IS NULL` ⇒ `(ST-0004, 2026-06-21)`
- every `stock_daily.store_id ∈ physical stores` (incl. ST-0011), never `WEB`
