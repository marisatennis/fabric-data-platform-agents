---
id: D-0001
title: Net revenue = ex-VAT, after line discounts, before card fees
template_version: '0.1'
status: approved
date_proposed: '2026-06-16'
date_decided: '2026-06-17'
proposer:
  name: James Okonkwo
  role: Head of Trading Analytics
  email: james.okonkwo@kingswayretail.co.uk
approver:
  name: Mark Davies
  role: business
  email: mark.davies@kingswayretail.co.uk
affects_requirements:
- US-001
- M-001
affects_sources:
- S-001
approval_evidence:
- type: email
  message_id: <KWR-FIN-20260617-0412@kingswayretail.co.uk>
  subject: 'RE: Net revenue definition for the trading pack'
  from: mark.davies@kingswayretail.co.uk
  received_at: '2026-06-17T10:45:12+01:00'
  quote: Consider the net revenue definition approved from a finance standpoint.
---

## Context
The trading pack's headline number must match the management accounts.
Commercial bonuses are paid on it. POS till prices are VAT-inclusive; the old
Retail DW mixed card fees and delivery income into revenue and lost trust.

## Decision
Net revenue = gross takings **excluding VAT** (flat ÷1.2, all lines are
standard-rated), **after line-level discounts**, **before card fees**.
Returns (negative-quantity lines) net off in the week the return happens,
not the week of the original sale.

## Consequences
The build divides POS money columns by 1.2; card fees and delivery income are
excluded from f_sales_line revenue. Supplier-funded markdown treatment remains
open (OQ-002) and does not block this definition.
