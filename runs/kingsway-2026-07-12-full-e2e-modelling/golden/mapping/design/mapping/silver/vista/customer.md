## Document Title: [vista customer Mapping]

## silver layer table

### Silver layer table containing one row per customer (plus explicit UNKNOWN member).

### silver.vista.customer

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.vista.customer`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.vista.customer (alias src).
2. `dedupe` (dedupe) — dedupe_keep_last partitioned by customer_id.
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (customer_id).
