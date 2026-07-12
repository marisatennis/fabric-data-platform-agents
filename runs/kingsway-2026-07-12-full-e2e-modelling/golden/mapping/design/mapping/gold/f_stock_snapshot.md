## Document Title: [f_stock_snapshot Mapping]

## gold layer table

### Gold fact table (periodic_snapshot) containing one row per store per SKU per day (periodic snapshot fact).

### gold.fact.f_stock_snapshot

#### Load Mode

- Incremental --> [LastModifiedDate]

#### Join Graph (optional)

- consolidate: `f0.store_id` = `f1.store_id` (`left`)
- lookup `FK_StoreID`: `fact.store_id` = `d_store.store_id` → resolve `StoreID` (`left`)
- lookup `FK_ProductID`: `fact.sku` = `d_product.sku` → resolve `ProductID` (`left`)
- lookup `FK_DateID`: `fact.snapshot_date` = `d_date.date` → resolve `DateID` (`left`)

#### Stage Chain

1. `base` (base) — Project + cast measures and business keys from silver.stock.stock_snapshot.
2. `join_sources` (join) — Consolidate silver.stock.stock_receipt (f1) onto f0 — `f0.store_id` = `f1.store_id` (`left`)  *(inferred — confirm)*.
3. `lookup_d_store` (lookup) — Resolve FK_StoreID: `fact.store_id` = `d_store.store_id` → resolve `StoreID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
4. `lookup_d_product` (lookup) — Resolve FK_ProductID: `fact.sku` = `d_product.sku` → resolve `ProductID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
5. `lookup_d_date` (lookup) — Resolve FK_DateID: `fact.date` = `d_date.date` → resolve `DateID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
6. `aggregate` (aggregate) — Aggregate measures to the snapshot grain: one row per store per SKU per day (periodic snapshot fact).

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| stock_snapshot | silver.stock_snapshot | store_id, sku, snapshot_date | StockSnapshotNaturalID | Yes | STRING | No | Unknown | No | Natural/business key |
| stock_snapshot | silver.stock_snapshot | (lookup d_store.StoreID) | FK_StoreID | No | STRING | No | Unknown | No |  |
| stock_snapshot | silver.stock_snapshot | (lookup d_product.ProductID) | FK_ProductID | No | STRING | No | Unknown | No |  |
| stock_snapshot | silver.stock_snapshot | (lookup d_date.DateID) | FK_DateID | No | STRING | No | Unknown | No |  |
| stock_snapshot | silver.stock_snapshot | qty_on_hand | Stock on hand | No | DECIMAL(18,2) | No |  | No | qty_on_hand from the nightly snapshot — the closing position of the previous trading day (snapshot job runs ~02:00; NOT the morning opening position). Semi-additive — never sum across days. |
| stock_snapshot | silver.stock_snapshot | stockout count | Stockout count | No | DECIMAL(18,2) | No |  | No | Daily count of ranged store×SKU positions with qty_on_hand = 0 at close. Zero, not "low". (Sample data reference — KW-1042 Everyday Wrap Dress is out of stock ~56% of store-days.) |
| stock_snapshot | silver.stock_snapshot | days of cover | Days of cover | No | DECIMAL(18,2) | No |  | No | Stock on hand ÷ average daily units sold over the trailing 28 days (from f_sales_line — cross-product dependency on the conformed store and product dimensions). Missing snapshot days (DQ-006) are unknown, not zero; negative on-hand rows (DQ-005) excluded. |
| stock_snapshot | silver.stock_snapshot | shrinkage (units) | Shrinkage (units) | No | DECIMAL(18,2) | No |  | No | Prior-day stock on hand + receipts − units sold − current stock on hand, per store×SKU×day. Caveat — Glasgow's raw negative adjustments (DQ-005) already embed shrinkage; flag, don't double-count. |
| stock_snapshot | silver.stock_snapshot | (source watermark) | LastModifiedDate | No | TIMESTAMP | No |  | Yes |  |

#### Data Quality Rules (optional)

- `StockSnapshotNaturalID` — `not_null` → `reject`

#### Semantic Model

**Measures**

- `Stock on hand` [sum/semi_additive] = `CALCULATE(SUM(f_stock_snapshot[stock_on_hand]), LASTDATE(d_date[date]))  -- semi-additive: sum across non-date dims, last value over time` *(inferred — confirm)*
- `Stockout count` [count/additive] = `CALCULATE(COUNTROWS(f_stock_snapshot), f_stock_snapshot[qty_on_hand] = 0)` filter: `qty_on_hand = 0` — format `#,##0`
- `Days of cover` [derived/non_additive] = `Stock on hand ÷ average daily units sold over the trailing 28 days (from f_sales_line — cross-product dependency on the conformed store and product dimensions). Missing snapshot days (DQ-006) are unknown, not zero; negative on-hand rows (DQ-005) excluded.` *(inferred — confirm)* — format `#,##0.0`
- `Shrinkage (units)` [derived/non_additive] = `Prior-day stock on hand + receipts − units sold − current stock on hand, per store×SKU×day. Caveat — Glasgow's raw negative adjustments (DQ-005) already embed shrinkage; flag, don't double-count.` *(inferred — confirm)* — format `#,##0.0`

**Relationships**

- `f_stock_snapshot[FK_StoreID]` -> `d_store[StoreID]` (many-to-one)
- `f_stock_snapshot[FK_ProductID]` -> `d_product[ProductID]` (many-to-one)
- `f_stock_snapshot[FK_DateID]` -> `d_date[DateID]` (many-to-one)

**Filters**

- `Stockout count` applies `qty_on_hand = 0`
