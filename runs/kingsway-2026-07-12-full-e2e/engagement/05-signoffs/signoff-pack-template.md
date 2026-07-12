---
template_version: 0.1
template_type: phase-signoff-pack

# === Identity ===
signoff_id: SO-<phase>-<NN>                  # e.g. SO-use_case-01
phase: use_case                              # use_case | data_custodians | sources_quality | design_refinement
date_generated: YYYY-MM-DD
date_issued: null                            # when sent to client
date_signed: null                            # when fully signed
status: draft                                # draft | issued | partially-signed | signed | rejected

# === Signers ===
# Both approvers (technical + business) from Q1.5 / Q1.6 of the intake questionnaire.
signers:
  - name: ""
    role: "Business approver"
    email: ""
    signed_at: null
    method: ""                               # wet-signature | docusign | adobe-sign | countersigned-email | meeting-confirmation
    evidence_ref: ""                         # path under ../04-evidence/signoffs/
  - name: ""
    role: "Technical approver"
    email: ""
    signed_at: null
    method: ""
    evidence_ref: ""

# === Scope of this signoff ===
# Items from the catalog and decision log that this pack locks in.
covers:
  use_cases: []                              # [UC-001, …]
  user_stories: []                           # [US-014, …]
  sources: []                                # [S-001, …]
  data_quality_findings: []                  # [DQ-001, …]
  silver_entities: []                        # [SE-001, …]
  facts: []                                  # [f_monthly_adviser_aum, …]
  metrics: []                                # [M-007, …]
  dimensions: []                             # [D-001, …]
  nfrs: []                                   # [NFR-001, …]
  decisions: []                              # [D-0001, …]
---

# Phase Sign-off — <Phase name> — <Client name>

> **What this is.** A formal snapshot at the close of a discovery phase. Aggregates everything approved in this phase into a single document for the named approvers to sign. Once signed, the underlying items are **locked in** — subsequent changes require a new decision record (and may trigger a delta sign-off).
>
> **What this is not.** A status update or work-in-progress summary. Drafts, open questions, and unapproved items are deliberately excluded — they remain in the live catalog.

---

## 1. Phase summary

**Phase:** *use_case · data_custodians · sources_quality · design_refinement*

**Scope of this sign-off:** *(one paragraph; agent drafts, consultant edits)*

| | |
|---|---|
| Started | YYYY-MM-DD |
| Closing | YYYY-MM-DD |
| Working sessions | N |
| Source artifacts | N transcripts, N emails, N questionnaire responses |

---

## 2. Approved items

> Auto-populated by the discovery agent from the catalog and decision log. Regenerated whenever a covered item changes; any change after `status: signed` requires a delta sign-off.

### 2.1 Use cases *(if applicable to this phase)*

| UC ID | Title | Sponsor | Success criteria |
|-------|-------|---------|------------------|
| UC-001 | … | Jane Smith | … |

### 2.2 User stories *(if applicable to this phase)*

| US ID | Story | Use case | Owner |
|-------|-------|----------|-------|

### 2.3 Source systems *(if applicable to this phase)*

| S ID | Name | Business owner | Technical owner | Data owner | Access method |
|------|------|----------------|-----------------|------------|---------------|

### 2.4 Data quality findings + agreed remediations *(if applicable to this phase)*

| DQ ID | Source | Issue | Severity | Remediation | Owner |
|-------|--------|-------|----------|-------------|-------|

### 2.5 Facts, metrics, dimensions *(if applicable to this phase)*

*Snapshot of the relevant rows from the catalog's Fact × Dim × Metric matrix.*

### 2.6 Non-functional requirements *(if applicable to this phase)*

| NFR ID | Category | Requirement | Target | Owner |
|--------|----------|-------------|--------|-------|

### 2.7 Decisions

| D ID | Decision | Approver | Approval date | Affects |
|------|----------|----------|---------------|---------|
| D-0001 | … | Jane Smith | 2026-05-15 | … |

---

## 3. Out of scope for this phase

*Explicit list of items deferred to a later phase or excluded entirely. Prevents "but we thought…" disputes later.*

- …

---

## 4. Open items carried forward

*Open questions and contradictions still being worked. Listed here for transparency; **not** part of what's being signed off.*

| OQ ID | Item | Phase to resolve in |
|-------|------|---------------------|

---

## 5. Sign-off

By signing below, the named approvers confirm that the items in §2 represent the agreed state at the close of this phase, and that subsequent changes will go through the documented decision-record process.

**Business approver**
- Name: *<name>*
- Role: *<role>*
- Method: *wet-signature · DocuSign · Adobe Sign · countersigned email · meeting confirmation*
- Signed: __________________________  Date: ____________
- Evidence stored at: `../04-evidence/signoffs/<signoff_id>.<ext>`

**Technical approver**
- Name: *<name>*
- Role: *<role>*
- Method: *wet-signature · DocuSign · Adobe Sign · countersigned email · meeting confirmation*
- Signed: __________________________  Date: ____________
- Evidence stored at: `../04-evidence/signoffs/<signoff_id>.<ext>`

---

## 6. Change log

| Date | Change | By |
|------|--------|------|
| YYYY-MM-DD | Initial draft generated | Discovery agent |
| YYYY-MM-DD | Reviewed by consultant | *<consultant>* |
| YYYY-MM-DD | Issued to client for signature | *<consultant>* |
| YYYY-MM-DD | Signed | *<approver>* |
