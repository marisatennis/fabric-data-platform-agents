---
id: D-0014
title: Flag negative on-hand values at Glasgow as known behaviour
template_version: '0.1'
status: proposed
date_proposed: '2026-06-23'
proposer:
  name: Rachel Adams
  role: proposer
approver:
  name: TBD
  role: business
  email: tbd@tbd.tbd
affects_requirements: []
affects_sources: []
approval_evidence: []
---

## Context
Negative on-hand values have been identified at Glasgow. A decision was needed on whether to correct these values silently or treat them as an understood condition.

## Decision
Negative on-hand values at Glasgow will be flagged as known behaviour and will not be silently corrected.

## Consequences
Users and downstream consumers will see these values as flagged rather than amended without notice. Silent correction will not be applied for this case.