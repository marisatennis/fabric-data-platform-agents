## Document Title: [stockroom stock_snapshot Mapping]

## silver layer table

### Silver layer table containing one row per store per SKU per snapshot day.

### silver.stockroom.stock_snapshot

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.stockroom.stock_snapshot`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.stockroom.stock_snapshot (alias src).
2. `dedupe` (dedupe) — dedupe_keep_last partitioned by store_id, sku, snapshot_date.
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (store_id, sku, snapshot_date).
