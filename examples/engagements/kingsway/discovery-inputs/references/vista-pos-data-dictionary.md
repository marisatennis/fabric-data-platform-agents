# Vista POS — Order Store Data Dictionary (extract)

> Client-supplied reference document. Source: Kingsway IT wiki, "Vista POS
> integration" page, exported 2026-06-18 by Dan Hughes for the KPMG data
> platform engagement (see intake questionnaire Q4.10 (S-1)). Excerpted to
> the tables in scope; the full document covers 41 tables.
>
> Stored under `06-references/` in the engagement repo. Discovery cites this
> with `type: reference` citations (document_id: vista-pos-data-dictionary).

## ORDERS

One row per completed basket, written by the till (stores) or the web
checkout at payment. Extract cadence: nightly, incremental on ROW_MODIFIED.

| field | Vista name | notes |
|---|---|---|
| order_id | ORDER_REF | immutable once issued |
| order_datetime | TXN_TS | till local time; the web checkout writes UK time |
| store_id | SITE_CODE | SITE_CODE 'WEB' is the e-commerce virtual site |
| channel | CHANNEL_FLAG | derived: S = store till, O = online checkout |
| customer_id | CUST_REF | CUST_REF is optional and blank for guest checkout; store tills populate it only when a loyalty card is scanned |
| payment_method | TENDER_TYPE | first tender on split payments |
| order_status | STATUS | extract filtered to COMPLETED |

## ORDER_LINES

One row per scanned line. Exchanges and refunds are additional lines on a
new order, not edits to the original.

| field | Vista name | notes |
|---|---|---|
| order_line_id | LINE_REF | |
| sku | ITEM_CODE | as scanned — Vista does not validate ITEM_CODE against the product master at sale time |
| quantity | QTY | QTY is signed; refunds and exchanges post as negative quantities |
| unit_price | PRICE_INC | price charged, inclusive of VAT |
| line_discount | DISC_INC | promotional markdown applied at line level, inclusive of VAT |
| line_total | LINE_TOTAL | QTY × PRICE_INC − DISC_INC |

## CUSTOMERS

Registered customers only (web accounts + loyalty sign-ups). Guest
checkouts never create a row here.

| field | Vista name | notes |
|---|---|---|
| customer_id | CUST_REF | |
| loyalty_id | LOYALTY_NO | issued by the 2025 loyalty relaunch; legacy customers have no LOYALTY_NO |
| email / postcode | EMAIL, PCODE | PII — restricted extract columns |
