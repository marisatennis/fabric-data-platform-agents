## Document Title: [d_date Mapping]

## gold layer table

### Gold dimension table (conformed) containing calendar day (with UK trading-week and working-day attributes).

### gold.dimension.d_date

#### Load Mode

- Full

#### Join Graph (optional)

> Single-source, no dimension lookups.

#### Stage Chain

1. `base` (base) — Project the conformed attributes from silver.<system>.d_date; generate the surrogate key.

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| date | silver.date | (generated surrogate) | DateID | No | STRING | No | Unknown | No | Surrogate PK |
| date | silver.date | (natural key) | DateNaturalID | Yes | STRING | No | Unknown | No | Natural/business key |

#### Data Quality Rules (optional)

- `DateNaturalID` — `not_null` → `reject`
