## Document Title: [d_store Mapping]

## gold layer table

### Gold dimension table (conformed) containing store.

### gold.dimension.d_store

#### Load Mode

- Full

#### Join Graph (optional)

> Single-source, no dimension lookups.

#### Stage Chain

1. `base` (base) — Project the conformed attributes from silver.store.store; generate the surrogate key.

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| store | silver.store | (generated surrogate) | StoreID | No | STRING | No | Unknown | No | Surrogate PK |
| store | silver.store | store_id | StoreNaturalID | Yes | STRING | No | Unknown | No | Natural key (store_id) |

#### Data Quality Rules (optional)

- `StoreNaturalID` — `not_null` → `reject`
