---
template_version: '0.1'
template_type: client-intake-questionnaire
submitted_by: Emma Riley (Kingsway Retail Group)
submitted_on: '2026-06-10'
answers:
  Q1.1: Sarah Whitfield, Chief Commercial Officer, sarah.whitfield@kingswayretail.co.uk
  Q1.2: 'Priya Nair, Supply Chain Director — wants a trusted daily stock/availability
    view. James Okonkwo, Head of Trading Analytics — wants the Monday trading pack
    automated. Mark Davies, Finance Controller — cares that revenue/margin definitions
    match the management accounts.'
  Q1.3: Trading pack live for the August bank-holiday trading week; hard stop before
    the Christmas trading freeze (mid-November).
  Q1.5: Dan Hughes, IT Platform Lead (technical approver), dan.hughes@kingswayretail.co.uk
  Q1.6: Sarah Whitfield, CCO (business approver), sarah.whitfield@kingswayretail.co.uk
  Q1.7: Escalate to the exec sponsor group via Emma Riley if Sarah or Dan unavailable
    >5 working days.
  Q1.8: 'Sales/trading: James Okonkwo (Head of Trading Analytics). Supply chain/stock:
    Priya Nair (Supply Chain Director). Finance definitions: Mark Davies (Finance
    Controller).'
  Q2.1: UK omnichannel retailer — 11 physical stores plus web. Commercial team trades
    weekly off a manually-built pack; supply chain has no single stock view across
    stores.
  Q2.2: The Monday trading pack produced automatically — like-for-like sales, margin
    and discount by store, channel and category, on desks by 09:00.
  Q2.3: 'a) What were like-for-like sales last week by store and channel? b) Where
    are we out of stock or thin on cover, store by SKU, every morning? c) What is
    the sale/markdown actually costing us in margin?'
  Q2.4: Commercial (sales product) and Supply Chain (stock product); finance owns
    the definitions.
  Q3.1: Excel workbooks over extracts from the old Retail DW (SQL Server, unloved),
    plus a nightly stock email from StockRoom that nobody trusts.
  Q3.2: Monday pack takes a full morning of manual work; sales and stock numbers
    never reconcile because they come from different spreadsheets; margin report
    breaks when clearance lines hit discontinued SKUs.
  Q3.3: Retail DW will run in parallel for one quarter after go-live, then be retired.
  Q3.4: Microsoft E5 estate; Fabric capacity already provisioned (F64, UK South);
    Power BI in use across commercial.
  Q4.1 (S-1): Vista POS + web checkout (single order store), Vista Retail Solutions
  Q4.2 (S-1): James Okonkwo, Head of Trading Analytics
  Q4.3 (S-1): Dan Hughes, IT Platform Lead
  Q4.4 (S-1): Nightly CSV extract to landing (orders, order_lines, customers)
  Q4.5 (S-1): Nightly, ~03:00
  Q4.6 (S-1): Order lines ~46M rows (3 years), ~120 GB total, ~8%/yr growth
  Q4.7 (S-1): Modified-date column on the order store
  Q4.8 (S-1): Yes — customer name, email, postcode (customers file)
  Q4.9 (S-1): Guest checkout means no customer on a large share of online orders;
    in-store customer capture only on loyalty scan; loyalty numbers sparse since
    the relaunch stalled.
  Q4.10 (S-1): Vista data dictionary on the IT wiki; sample extracts attached.
  Q4.1 (S-2): Merlin product master (PIM), in-house on SQL Server
  Q4.2 (S-2): James Okonkwo (interim — hierarchy ownership under discussion)
  Q4.3 (S-2): Dan Hughes, IT Platform Lead
  Q4.4 (S-2): Weekly full CSV export (products, categories)
  Q4.5 (S-2): Weekly full reload (no change feed)
  Q4.6 (S-2): ~24k live SKUs; small
  Q4.7 (S-2): Full reload — compare consecutive loads to detect change
  Q4.8 (S-2): No
  Q4.9 (S-2): Duplicate SKU rows left behind by the February supplier-feed re-import;
    prices/costs overwritten in place (no history); discontinued SKUs purged while
    still selling through clearance.
  Q4.10 (S-2): No formal dictionary; Emma Riley holds tribal knowledge.
  Q4.1 (S-3): Property store list (SharePoint list)
  Q4.2 (S-3): Property team (via Emma Riley for data queries)
  Q4.3 (S-3): Dan Hughes (SharePoint admin)
  Q4.4 (S-3): Ad-hoc CSV export of the list
  Q4.5 (S-3): 'On change (in practice: sporadic — expect staleness)'
  Q4.6 (S-3): 12 rows including the web store
  Q4.7 (S-3): Full reload
  Q4.8 (S-3): No
  Q4.9 (S-3): New stores are slow to appear — trading systems see them first.
  Q4.1 (S-4): StockRoom WMS (inventory), in-house
  Q4.2 (S-4): Priya Nair, Supply Chain Director
  Q4.3 (S-4): Tom Gallagher, Inventory Systems Manager
  Q4.4 (S-4): Nightly snapshot CSV + receipts CSV to landing
  Q4.5 (S-4): Nightly ~02:00 (snapshot); receipts on delivery days (Mon/Thu)
  Q4.6 (S-4): Snapshot ~380M rows (2 years, all stores × SKUs × days), ~90 GB
  Q4.7 (S-4): Snapshot is append-only by snapshot_date; receipts append-only
  Q4.8 (S-4): No
  Q4.9 (S-4): Occasional negative on-hand from store shrinkage adjustments; snapshot
    job occasionally fails for a store-night and leaves a gap.
  Q4.10 (S-4): StockRoom feed spec (Tom Gallagher owns it).
  Q5.1: Commercial exec + trading team (sales); supply chain + store ops (stock);
    board pack monthly.
  Q5.2: Power BI reports + a governed semantic model for self-serve.
  Q5.4: Daily grain for both products; price/cost history must be preserved as it
    changes (product master overwrites in place).
  Q5.5: 3 years of sales history; 13 months of daily stock snapshots (then monthly).
  Q6.1: Internal classification scheme; customer file is Confidential, rest Internal.
  Q6.2: All data must remain in the UK (UK South); no cross-region replication.
  Q6.3: 'Sales transactions: 7 years (finance). Customer file: while active + 2 years.
    Stock snapshots: 13 months daily then monthly aggregates.'
  Q6.4: Yes — GDPR erasure requests must be supportable on the customer file.
  Q6.6: 'S-1: James Okonkwo. S-2: James Okonkwo (interim). S-3: Property team. S-4:
    Priya Nair.'
  Q7.1: Data available by 07:00 UK each weekday; trading pack out by 09:00 Monday.
  Q7.2: Business-hours availability is sufficient.
  Q7.4: ~80 concurrent report users on Monday mornings.
  Q9.1: Teams channel (Kingsway–KPMG Data Platform).
  Q9.2: Weekly 30-min progress call, fortnightly demo.
  Q9.4: Decisions confirmed within 3 working days of a written summary.
attachments:
- https://kpmguk.sharepoint.com/sites/kingsway/intake/sample-vista-extract.zip
- https://kpmguk.sharepoint.com/sites/kingsway/intake/stockroom-feed-spec.pdf
---

> Submitted ahead of the 16 June kickoff. Volumes are estimates from Dan Hughes;
> the data-quality notes under Q4.9 are Emma Riley's starting list — the
> profiling exercise should treat them as leads, not a complete inventory.
