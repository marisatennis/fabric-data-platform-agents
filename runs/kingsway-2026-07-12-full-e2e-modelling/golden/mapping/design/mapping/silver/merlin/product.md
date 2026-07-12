## Document Title: [merlin product Mapping]

## silver layer table

### Silver layer table containing one row per SKU per validity period (SCD2).

### silver.merlin.product

#### Load Mode

- Full

#### Source Inputs

- `src` → `bronze.merlin.product`

#### Join Graph (optional)

> Single-source — no join.

#### Stage Chain

1. `base` (base) — Project + cast columns from bronze.merlin.product (alias src).
2. `dedupe` (dedupe) — on duplicate sku keep the row with the latest updated_at (DQ-002)
3. `check_duplicates` (check_duplicates) — Reject rows with duplicate natural key (sku).
4. `scd_history` (scd_history) — SCD2 merge on sku: close prior version, open new.
