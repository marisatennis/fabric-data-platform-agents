---
id: D-0003
title: 'Like-for-like definition: stores trading ≥52 weeks, excluding refit closures >2 weeks'
template_version: '0.1'
status: approved
date_proposed: '2026-06-16'
date_decided: '2026-06-30'
proposer:
  name: James Okonkwo
  role: Head of Trading Analytics
  email: james.okonkwo@kingswayretail.co.uk
approver:
  name: Sarah Whitfield
  role: business
  email: sarah.whitfield@kingswayretail.co.uk
affects_requirements:
- US-001
- US-008
- M-001
affects_sources:
- S-003
approval_evidence:
- type: meeting
  meeting_id: design-review-2026-06-30
  sharepoint_url: https://kpmguk.sharepoint.com/sites/kingsway/transcripts/design-review-2026-06-30.vtt
  timestamp: 00:03:20
  speaker: Sarah Whitfield
  quote: Agreed, write that down as the definition
- type: email
  message_id: <KWR-EXEC-20260701-0033@kingswayretail.co.uk>
  subject: 'RE: Kingsway data platform - scope one-pager'
  from: sarah.whitfield@kingswayretail.co.uk
  received_at: '2026-07-01T17:22:05+01:00'
  quote: Final, not to be reopened.
---

## Context
Two conflicting definitions were in play (OQ-004): James's team applied
"trading ≥52 weeks, full stop" (kickoff); Sarah held that refit closures have
always been excluded too — a Bristol refit once skewed a quarter (design
review). One mechanical rule was needed.

## Decision
A store is like-for-like eligible when it has been **trading ≥52 weeks** AND
has **not been closed for refit for more than 2 consecutive weeks** in the
comparison period.

## Consequences
LFL eligibility is derivable from d_store (open_date + closure periods).
ST-0010 York Outlet (opened 2025-09-15) drops out of LFL until autumn 2026.
Supersedes the kickoff-era US-001 wording (replaced by US-008); countersigned
in Sarah's 1 July sign-off email.
