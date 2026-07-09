---
id: D-0002
title: Product price/cost history kept as SCD2 on d_product (platform-side)
template_version: '0.1'
status: approved
date_proposed: '2026-06-16'
date_decided: '2026-06-30'
proposer:
  name: Emma Riley
  role: Data & Insights Lead
  email: emma.riley@kingswayretail.co.uk
approver:
  name: Dan Hughes
  role: technical
  email: dan.hughes@kingswayretail.co.uk
affects_requirements:
- US-002
- M-003
affects_sources:
- S-002
approval_evidence:
- type: meeting
  meeting_id: design-review-2026-06-30
  sharepoint_url: https://kpmguk.sharepoint.com/sites/kingsway/transcripts/design-review-2026-06-30.vtt
  timestamp: 00:04:10
  speaker: Dan Hughes
  quote: keep the full price history as type two on product, Merlin can't do it
    so the platform has to
---

## Context
Merlin (the product master) overwrites price and cost in place — prices moved
on 10 June 2026 and the old values were lost at source. Margin must be computed
with the cost in effect at the time of sale (US-002), and the weekly feed is a
full reload with no change feed.

## Decision
The platform derives and keeps price/cost history itself: d_product is a
**type-2 dimension** (effective-dated rows, Valid_From/Valid_To, Is_Current),
built by comparing consecutive weekly full loads of `products.csv`.

## Consequences
f_sales_line resolves FK_ProductID against the SCD2 row valid at the order
date. The duplicate-SKU rows from the February re-import (DQ-002) are deduped
(keep latest `updated_at`) *before* SCD2 derivation so stale rows don't create
phantom versions.
