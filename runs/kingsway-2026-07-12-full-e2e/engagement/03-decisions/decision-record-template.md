---
# === Identity ===
id: D-NNNN                                    # zero-padded, sequential per engagement
title: "<imperative phrase — e.g. 'Deduplicate clients to primary adviser'>"
template_version: 0.1

# === Lifecycle ===
status: proposed                              # proposed | approved | rejected | superseded
date_proposed: YYYY-MM-DD
date_decided: null                            # filled when status moves off "proposed"
supersedes: null                              # e.g. D-0017
superseded_by: null

# === People ===
proposer: "<name (org)>"                      # who drafted the decision
approver:
  name: ""                                    # the named approver from Q1.5 or Q1.6
  role: ""                                    # technical | business
  email: ""

# === Linkage ===
affects_requirements: []                      # e.g. [R-silver-001, R-rule-014]
affects_sources: []                           # e.g. [R-source-001]

# === Approval evidence ===
# At least one entry required when status = approved.
# Multiple entries allowed (e.g. confirmed verbally in meeting AND in writing).
approval_evidence: []
# Example shapes (uncomment when filling in):
#   - type: email
#     message_id: "<CAGxYz...@mail.client.com>"
#     subject: ""
#     from: ""
#     received_at: YYYY-MM-DDTHH:MM:SSZ
#     sharepoint_url: ""                      # archived .eml or screenshot
#     quote: ""                               # the sentence that constitutes approval
#   - type: meeting
#     meeting_id: ""                          # e.g. "2026-05-14-kickoff"
#     sharepoint_url: ""                      # link to recording / transcript
#     timestamp: "HH:MM:SS"
#     speaker: ""                             # who said the words
#     quote: ""                               # verbatim approval phrase
---

# D-NNNN — <Title>

## Context

*Why is this decision being made now? What changed, what's blocked without it, what's the surrounding situation? Keep to 3–6 sentences. Reference requirement IDs and source artifacts (`R-silver-001`, `Q4.7`, `transcript 2026-05-14 00:42:15`).*

## Options considered

> List every option that was seriously discussed, including the one chosen. "Status quo / do nothing" is always a valid option to list.

1. **Option A — <short label>**
   - Description:
   - Pros:
   - Cons:
2. **Option B — <short label>**
   - Description:
   - Pros:
   - Cons:
3. **Option C — <short label>**
   - Description:
   - Pros:
   - Cons:

## Decision

*The chosen option in one sentence, then any decisive specifics (parameter values, thresholds, named entities). A reader should be able to act on this paragraph alone.*

## Rationale

*Why this option over the others. Tie back to constraints from §1 (engagement context), source-system realities from §2, or named stakeholder priorities. This is the field that defends the decision when it's revisited 18 months later.*

## Consequences

- **Implications for the platform:**
- **Implications for the client:**
- **What we are explicitly giving up by choosing this option:**
- **Follow-up actions / tickets created:**

## Approval

*Filled when `status` moves to `approved`. The structured `approval_evidence` in frontmatter is the authoritative record; this prose section is the human-readable rendering for the portal.*

> Approved by **<name, role>** on **YYYY-MM-DD** via *<email / meeting / signed doc>*.
>
> **Evidence:**
> - *(email)* "<verbatim approval sentence>" — see `04-evidence/emails/DNNNN-approval.eml`
> - *(meeting)* "<verbatim approval sentence>" — `2026-05-14-kickoff` at `00:42:15`

## Change log

| Date | Change | By |
|------|--------|------|
| YYYY-MM-DD | Drafted from transcript 2026-05-14 00:42:15 | Discovery agent |
| YYYY-MM-DD | Reviewed and edited | <consultant> |
| YYYY-MM-DD | Status → approved; evidence attached | Approval-capture agent |
