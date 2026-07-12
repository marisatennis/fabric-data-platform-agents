## Document Title: [vista pos_order Mapping]

## silver layer table

### Silver layer table containing one row per order.

### silver.vista.pos_order

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.vista.pos_order`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.vista.pos_order (alias src).
2. `dedupe` (dedupe) — dedupe_keep_last partitioned by order_id.
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (order_id).
