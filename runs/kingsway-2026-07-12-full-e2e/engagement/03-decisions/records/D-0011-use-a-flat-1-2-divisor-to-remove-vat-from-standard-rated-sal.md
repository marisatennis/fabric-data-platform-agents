---
id: D-0011
title: Use a flat 1.2 divisor to remove VAT from standard-rated sales
template_version: '0.1'
status: proposed
date_proposed: '2026-06-17'
proposer:
  name: Mark Davies / Finance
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
Finance stated that all sold items are treated as standard-rated for VAT in this context.

## Decision
Remove VAT using a flat 1.2 divisor for standard-rated lines.

## Consequences
VAT removal in the relevant calculations will use a single divisor rather than item-specific treatment.