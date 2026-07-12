## Document Title: [f_sales_line Mapping]

## gold layer table

### Gold fact table (transaction) containing one row per order line (transaction fact).

### gold.fact.f_sales_line

#### Load Mode

- Incremental --> [LastModifiedDate]

#### Join Graph (optional)

- consolidate: `f0.order_id` = `f1.order_id` (`left`)
- lookup `FK_StoreID`: `fact.store_id` = `d_store.store_id` → resolve `StoreID` (`left`)
- lookup `FK_ProductID`: `fact.sku` = `d_product.sku` → resolve `ProductID` (`left`)
- lookup `FK_CustomerID`: `fact.customer_id` = `d_customer.customer_id` → resolve `CustomerID` (`left`)
- lookup `FK_ChannelID`: `fact.channel` = `d_channel.channel` → resolve `ChannelID` (`left`)
- lookup `FK_DateID`: `fact.order_datetime` = `d_date.date` → resolve `DateID` (`left`)

#### Stage Chain

1. `base` (base) — Project + cast measures and business keys from silver.pos.pos_order.
2. `join_sources` (join) — Consolidate silver.pos.pos_order_line (f1) onto f0 — `f0.order_id` = `f1.order_id` (`left`)  *(inferred — confirm)*.
3. `lookup_d_store` (lookup) — Resolve FK_StoreID: `fact.store_id` = `d_store.store_id` → resolve `StoreID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
4. `lookup_d_product` (lookup) — Resolve FK_ProductID: `fact.sku` = `d_product.sku` → resolve `ProductID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
5. `lookup_d_customer` (lookup) — Resolve FK_CustomerID: `fact.customer_id` = `d_customer.customer_id` → resolve `CustomerID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
6. `lookup_d_channel` (lookup) — Resolve FK_ChannelID: `fact.channel` = `d_channel.channel` → resolve `ChannelID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.
7. `lookup_d_date` (lookup) — Resolve FK_DateID: `fact.date` = `d_date.date` → resolve `DateID` (`left`)  *(inferred — confirm)*. Fall back to the UNKNOWN member on no match.

#### Field Mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Partition Field | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pos_order | silver.pos_order | order_id | SalesLineNaturalID | Yes | STRING | No | Unknown | No | Natural/business key |
| pos_order | silver.pos_order | (lookup d_store.StoreID) | FK_StoreID | No | STRING | No | Unknown | No |  |
| pos_order | silver.pos_order | (lookup d_product.ProductID) | FK_ProductID | No | STRING | No | Unknown | No |  |
| pos_order | silver.pos_order | (lookup d_customer.CustomerID) | FK_CustomerID | No | STRING | No | Unknown | No |  |
| pos_order | silver.pos_order | (lookup d_channel.ChannelID) | FK_ChannelID | No | STRING | No | Unknown | No |  |
| pos_order | silver.pos_order | (lookup d_date.DateID) | FK_DateID | No | STRING | No | Unknown | No |  |
| pos_order | silver.pos_order | line_total | Net revenue | No | DECIMAL(18,2) | No |  | No | Gross takings excluding VAT (POS unit_price is VAT-inclusive — divide by 1.2), after line-level discounts, before card fees. Returns (negative-quantity lines) net off in the week the return happens. |
| pos_order | silver.pos_order | quantity | Units sold | No | DECIMAL(18,2) | No |  | No | Sum of order-line quantity, including negative return/exchange lines |
| pos_order | silver.pos_order | unit_cost | Gross margin | No | DECIMAL(18,2) | No |  | No | Net revenue minus (units × unit_cost effective at the date of sale, via the SCD2 product dimension — D-0002). Gross of supplier funding pending OQ-002. |
| pos_order | silver.pos_order | line_discount | Markdown / discount spend | No | DECIMAL(18,2) | No |  | No | Sum of line_discount excluding VAT (divide by 1.2). Reference case is the mid-season sale, 20% off Womenswear 12–22 June 2026. |
| pos_order | silver.pos_order | (source watermark) | LastModifiedDate | No | TIMESTAMP | No |  | Yes |  |

#### Data Quality Rules (optional)

- `SalesLineNaturalID` — `not_null` → `reject`

#### Semantic Model

**Measures**

- `Net revenue` [sum/additive] = `SUM(f_sales_line[net_revenue])` — format `£#,##0.00`
- `Units sold` [sum/additive] = `SUM(f_sales_line[units_sold])`
- `Gross margin` [derived/non_additive] = `Net revenue minus (units × unit_cost effective at the date of sale, via the SCD2 product dimension — D-0002). Gross of supplier funding pending OQ-002.` *(inferred — confirm)* — format `£#,##0.00`
- `Markdown / discount spend` [sum/additive] = `SUM(f_sales_line[markdown_discount_spend])` — format `£#,##0.00`

**Relationships**

- `f_sales_line[FK_StoreID]` -> `d_store[StoreID]` (many-to-one)
- `f_sales_line[FK_ProductID]` -> `d_product[ProductID]` (many-to-one)
- `f_sales_line[FK_CustomerID]` -> `d_customer[CustomerID]` (many-to-one)
- `f_sales_line[FK_ChannelID]` -> `d_channel[ChannelID]` (many-to-one)
- `f_sales_line[FK_DateID]` -> `d_date[DateID]` (many-to-one)
