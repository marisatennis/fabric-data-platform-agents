---
id: D-0004
title: Customer-level analytics deferred to phase 2 (loyalty data too sparse)
template_version: '0.1'
status: approved
date_proposed: '2026-06-16'
date_decided: '2026-06-16'
proposer:
  name: Sarah Whitfield
  role: Chief Commercial Officer
  email: sarah.whitfield@kingswayretail.co.uk
approver:
  name: Sarah Whitfield
  role: business
  email: sarah.whitfield@kingswayretail.co.uk
affects_requirements:
- US-009
- DQ-007
affects_sources:
- S-001
approval_evidence:
- type: meeting
  meeting_id: kickoff-2026-06-16
  sharepoint_url: https://kpmguk.sharepoint.com/sites/kingsway/transcripts/kickoff-2026-06-16.vtt
  timestamp: 00:13:30
  speaker: Sarah Whitfield
  quote: park anything customer-level for phase two
- type: email
  message_id: <KWR-EXEC-20260701-0033@kingswayretail.co.uk>
  subject: 'RE: Kingsway data platform - scope one-pager'
  from: sarah.whitfield@kingswayretail.co.uk
  received_at: '2026-07-01T17:22:05+01:00'
  quote: Customer-level analytics stays out of phase one
---

## Context
~40% of online orders are guest checkout, in-store capture happens only on
loyalty scans, and the loyalty relaunch stalled (~75% of the customer file has
no loyalty number — DQ-007). Repeat-purchase / segment analytics can't produce
trustworthy numbers on this data.

## Decision
Phase 1 delivers sales and stock only. Customer-level analytics (US-009) is
deferred to phase 2, to be revisited after the loyalty relaunch.

## Consequences
d_customer is still built (it's needed for revenue reconciliation via the
UNKNOWN member, D-0005) but no customer-level marts or reports ship in phase 1.
US-009 is parked as draft with `superseded_by: D-0004`; DQ-001/DQ-007 are
accepted-risk for this phase. Reaffirmed in the 1 July scope sign-off.
