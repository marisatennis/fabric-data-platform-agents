## Document Title: [stockroom stock_receipt Mapping]

## silver layer table

### Silver layer table containing one row per delivery line.

### silver.stockroom.stock_receipt

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.stockroom.stock_receipt`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.stockroom.stock_receipt (alias src).
2. `dedupe` (dedupe) — dedupe_keep_last partitioned by receipt_id.
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (receipt_id).
