## Document Title: [vista pos_order_line Mapping]

## silver layer table

### Silver layer table containing one row per order line.

### silver.vista.pos_order_line

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.vista.pos_order_line`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.vista.pos_order_line (alias src).
2. `dedupe` (dedupe) — dedupe_keep_last partitioned by order_line_id.
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (order_line_id).
