## Document Title: [d_customer Mapping]

## gold layer table

### Gold dimension table (standalone) containing customer (with explicit UNKNOWN member for guest/anonymous orders).

### gold.dimension.d_customer

#### Load Mode

- Full

#### Join Graph (optional)

> Single-source, no dimension lookups.

#### Stage Chain

1. `base` (base) — Project the conformed attributes from silver.customer.customer; generate the surrogate key.

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| customer | silver.customer | (generated surrogate) | CustomerID | No | STRING | No | Unknown | No | Surrogate PK |
| customer | silver.customer | customer_id | CustomerNaturalID | Yes | STRING | No | Unknown | No | Natural key (customer_id) |

#### Data Quality Rules (optional)

- `CustomerNaturalID` — `not_null` → `reject`
