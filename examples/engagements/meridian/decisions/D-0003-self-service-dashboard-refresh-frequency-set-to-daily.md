---
id: D-0003
title: Self-service dashboard refresh frequency set to daily
template_version: '0.1'
status: approved
date_proposed: '2026-05-12'
date_decided: '2026-05-19'
proposer:
  name: Maria Okafor
  role: Head of Distribution Ops
  email: maria.okafor@meridiancapital.com
approver:
  name: Maria Okafor
  role: business
  email: maria.okafor@meridiancapital.com
affects_requirements:
- US-003
affects_sources: []
approval_evidence:
- type: teams-card
  approver_aad_id: a1b2c3d4-teams
  approver_name: Maria Okafor
  approver_email: maria.okafor@meridiancapital.com
  responded_at: '2026-05-19T14:05:00Z'
  conversation_id: 19:meridian-discovery@thread.tacv2
  card_prompt: Self-service dashboard refresh frequency set to daily
---

## Context
Regional heads asked for a self-service dashboard; refresh cadence was open.

## Decision
The dashboard refreshes daily.

## Consequences
Nightly source loads must complete before the daily refresh window.