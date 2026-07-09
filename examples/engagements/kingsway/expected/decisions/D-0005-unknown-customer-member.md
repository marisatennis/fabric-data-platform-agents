---
id: D-0005
title: Guest/anonymous orders map to an explicit UNKNOWN member on d_customer
template_version: '0.1'
status: approved
date_proposed: '2026-06-16'
date_decided: '2026-06-30'
proposer:
  name: Emma Riley
  role: Data & Insights Lead
  email: emma.riley@kingswayretail.co.uk
approver:
  name: James Okonkwo
  role: business
  email: james.okonkwo@kingswayretail.co.uk
affects_requirements:
- DQ-001
- US-003
affects_sources:
- S-001
approval_evidence:
- type: meeting
  meeting_id: design-review-2026-06-30
  sharepoint_url: https://kpmguk.sharepoint.com/sites/kingsway/transcripts/design-review-2026-06-30.vtt
  timestamp: 00:05:05
  speaker: James Okonkwo
  quote: guest orders should roll up to an unknown customer bucket rather than
    dropping off the report
---

## Context
42% of online orders are guest checkout and most till sales have no loyalty
scan, so `customer_id` is empty on ~60% of orders (DQ-001). Dropping those
rows (or inner-joining to d_customer) would make revenue irreconcilable with
finance.

## Decision
d_customer carries an explicit **UNKNOWN member** (sentinel key). All orders
with empty `customer_id` resolve FK_CustomerID to it. Revenue and units always
reconcile regardless of customer capture.

## Consequences
FK_CustomerID in f_sales_line is never null; the sentinel-rate check on this
FK is *expected* to run high (~60%) and its threshold must be set accordingly
rather than treated as a join failure. DQ-001 becomes accepted-risk for
phase 1.
