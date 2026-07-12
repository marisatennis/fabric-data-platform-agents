---
id: D-0001
title: Use the CRM as the system of record for the client-adviser relationship
template_version: '0.1'
status: approved
date_proposed: '2026-05-12'
date_decided: '2026-05-12'
proposer:
  name: Alex Hardy
  role: CDO
  email: alex.hardy@meridiancapital.com
approver:
  name: Priya Shah
  role: business
  email: priya.shah@meridiancapital.com
affects_requirements:
- US-003
affects_sources:
- S-001
approval_evidence:
- type: meeting
  meeting_id: kickoff-2026-05-12
  sharepoint_url: https://contoso.sharepoint.com/sites/meridian/transcripts/kickoff-2026-05-12.vtt
  timestamp: 00:00:55
  speaker: Alex Hardy
  quote: let's lock that in — the CRM is the system of record. Everyone happy? Good.
---

## Context
Client and adviser data live in both the CRM and the finance system. We need one authoritative source for the client-adviser relationship.

## Decision
The CRM (Salesforce) is the system of record for the client-adviser relationship.

## Consequences
The finance system is not authoritative for the client list. Wealth-team advisers not yet in the CRM are tracked as DQ-002.