## Document Title: [d_product Mapping]

## gold layer table

### Gold dimension table (conformed) containing SKU.

### gold.dimension.d_product

#### Load Mode

- Full

#### Join Graph (optional)

> Single-source, no dimension lookups.

#### Stage Chain

1. `base` (base) — Project the conformed attributes from silver.product.product; generate the surrogate key.
2. `scd_history` (scd_history) — SCD2 merge on sku: version attribute changes over Valid_From/Valid_To.

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| product | silver.product | (generated surrogate) | ProductID | No | STRING | No | Unknown | No | Surrogate PK |
| product | silver.product | sku | ProductNaturalID | Yes | STRING | No | Unknown | No | Natural key (sku) |
| product | silver.product | (SCD2 system column) | Valid_From | No | TIMESTAMP | No |  | No |  |
| product | silver.product | (SCD2 system column) | Valid_To | No | TIMESTAMP | Yes |  | No |  |
| product | silver.product | (SCD2 system column) | Is_Current | No | BOOLEAN | No |  | No |  |

#### Data Quality Rules (optional)

- `ProductNaturalID` — `not_null` → `reject`
