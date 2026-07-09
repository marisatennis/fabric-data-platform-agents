# Kingsway bronze load manifest

Maps each source CSV to its Fabric lakehouse bronze landing target. Upload is
a separate step (no live Fabric needed for this fixture): drop each file into
the lakehouse `Files/landing/<source_system>/<table>/` path, then register /
ingest to the bronze Delta table named below.

Convention: `bronze.<source_system>.<table>` — the `<source_system>` segment
must match the silver `extensions.source_system` used downstream
(`SILVER_ALLOWED_SOURCE_SYSTEMS` for this engagement:
`pos, product_master, store_master, inventory`).

| # | file | landing path (lakehouse Files/) | bronze table | load mode | watermark / notes |
|---|---|---|---|---|---|
| 1 | `pos/orders.csv` | `landing/pos/orders/` | `bronze.pos.orders` | incremental append | `order_datetime` (modified-date on source) |
| 2 | `pos/order_lines.csv` | `landing/pos/order_lines/` | `bronze.pos.order_lines` | incremental append | via parent order's watermark |
| 3 | `pos/customers.csv` | `landing/pos/customers/` | `bronze.pos.customers` | full overwrite nightly | **PII — restricted access; apply column-level masking on email/postcode** |
| 4 | `product_master/products.csv` | `landing/product_master/products/` | `bronze.product_master.products` | full overwrite weekly | full reload; keep load history for SCD2 derivation (`updated_at`) |
| 5 | `product_master/categories.csv` | `landing/product_master/categories/` | `bronze.product_master.categories` | full overwrite weekly | |
| 6 | `store_master/stores.csv` | `landing/store_master/stores/` | `bronze.store_master.stores` | full overwrite on change | ad-hoc SharePoint export — expect staleness (DQ-004) |
| 7 | `inventory/stock_daily.csv` | `landing/inventory/stock_daily/` | `bronze.inventory.stock_daily` | incremental append (partition by `snapshot_date`) | nightly ~02:00; snapshot reflects previous trading day |
| 8 | `inventory/stock_receipts.csv` | `landing/inventory/stock_receipts/` | `bronze.inventory.stock_receipts` | incremental append | `receipt_date` |

Bronze rules of engagement:

- **Land as-is.** Do not cleanse in bronze — the planted issues in
  `planted-dq-issues.md` must survive to bronze so profiling and silver DQ
  rules have something to find (that is the point of the fixture).
- Types on ingest: keep `qty_on_hand` nullable int (empty strings → NULL,
  negatives preserved); money columns `decimal(18,2)`; ids as string.
- CSV specifics: header row, CRLF line endings, comma-separated, no quoting
  edge cases.
