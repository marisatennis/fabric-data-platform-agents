## Document Title: [property store Mapping]

## silver layer table

### Silver layer table containing one row per store.

### silver.property.store

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.property.store`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.property.store (alias src).
2. `dedupe` (dedupe) — dedupe_keep_last partitioned by store_id.
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (store_id).
