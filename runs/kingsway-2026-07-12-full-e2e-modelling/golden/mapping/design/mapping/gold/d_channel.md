## Document Title: [d_channel Mapping]

## gold layer table

### Gold dimension table (standalone) containing sales channel (store / online).

### gold.dimension.d_channel

#### Load Mode

- Full

#### Join Graph (optional)

> Single-source, no dimension lookups.

#### Stage Chain

1. `base` (base) — Project the conformed attributes from silver.<system>.d_channel; generate the surrogate key.

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| channel | silver.channel | (generated surrogate) | ChannelID | No | STRING | No | Unknown | No | Surrogate PK |
| channel | silver.channel | (natural key) | ChannelNaturalID | Yes | STRING | No | Unknown | No | Natural/business key |

#### Data Quality Rules (optional)

- `ChannelNaturalID` — `not_null` → `reject`
