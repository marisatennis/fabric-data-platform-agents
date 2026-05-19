---
template_version: 0.2
template_type: requirements-catalog
engagement:
  client: ""
  project: ""
  start_date: YYYY-MM-DD
phase: use_case                     # use_case | data_custodians | sources_quality | design_refinement | locked
phase_signoff:
  use_case: null                    # null until signed off; then the signoff pack ID (SO-use_case-NN)
  data_custodians: null
  sources_quality: null
  design_refinement: null
status: draft                       # draft | in-review | approved
linked_questionnaire: ../00-intake/responses/<dated-response>.md
linked_decisions_dir: ../03-decisions/records/
linked_signoffs_dir: ../05-signoffs/
---

# Requirements Catalog — <Client / Engagement name>

> This document is the engagement's **living source of truth**. It grows through the four discovery phases (see `phase` in frontmatter):
>
> 1. `use_case` — business questions, audiences, user stories
> 2. `data_custodians` — source-system owners and access
> 3. `sources_quality` — source detail + data quality findings
> 4. `design_refinement` — facts, dimensions, metrics, NFRs, final shape
>
> **Every requirement carries a stable ID and at least one source citation** (questionnaire question, transcript timestamp, or email msg-id). No citation, no requirement.
>
> **Owners are first-class.** Every use case has a sponsor; every user story has an owner; every source has business, technical, and data owners; every silver entity and dimension has a data owner; every metric has a metric owner.

---

## 1. Use cases

*Populated primarily in Phase 1 (`use_case`).*

| UC ID | Title | Audience | Sponsor (name, role, email) | Success criteria | Status | Source |
|-------|-------|----------|------------------------------|------------------|--------|--------|
| UC-001 | _e.g._ Adviser performance vs. target | Sales leadership | Jane Smith, Head of Sales, jane@acme.com | "I can answer in <5 min: which advisers are >10% behind target this quarter" | draft | Q2.3a; transcript 2026-05-14 00:18:30 |

---

## 2. User stories

*Populated in Phase 1; refined through Phase 4. Each story is linked to a use case.*

| US ID | Story | Use case | Owner (name, role) | Linked sources | Linked metrics | Status | Source |
|-------|-------|----------|--------------------|----------------|----------------|--------|--------|
| US-014 | _e.g._ As a sales director, I want to see AUM by adviser by month, so that I can identify underperformers in monthly review | UC-001 | Jane Smith, Head of Sales | S-001, S-003 | M-007, M-009 | draft | transcript 2026-05-14 00:33:10 |

> **Story owner ≠ use-case sponsor.** A use case has one sponsor (the named approver). User stories within it may have different day-to-day owners — the people who articulate and validate the story. Both are recorded.

---

## 3. Source systems

*Populated in Phase 2 (`data_custodians`), detailed in Phase 3 (`sources_quality`). One YAML block per source.*

```yaml
sources:
  - id: S-001
    name: ""                          # e.g. "Salesforce CRM"
    vendor: ""

    business_owner:                   # who decides what's in it
      name: ""
      role: ""
      email: ""
    technical_owner:                  # who can grant access / runs the system
      name: ""
      role: ""
      email: ""
    data_owner:                       # accountable for accuracy, classification, retention
      name: ""
      role: ""
      email: ""

    access_method: ""                 # api | db-replica | file-drop | export | other
    refresh_cadence: ""               # real-time | hourly | nightly | weekly | on-demand
    volume:
      largest_table_rows: null
      total_gb: null
      annual_growth_pct: null
    change_detection: ""              # full-reload | cdc | modified-date | ledger | other

    contains_pii: null
    pii_categories: []                # [name, dob, financial, health, …]
    data_classification: ""           # internal | confidential | restricted
    sensitivity_notes: ""

    docs_link: ""                     # schema docs, dictionary
    sharepoint_url: ""                # raw schema docs, sample data location

    status: draft                     # draft | confirmed | approved
    source:
      - type: questionnaire
        ref: "Q4.x (S-1)"
      - type: transcript
        sharepoint_url: ""
        timestamp: ""
        quote: ""
    linked_decisions: []              # [D-0007, …]
```

### Notes per source

*Prose context that doesn't fit the YAML — e.g. "the CRM replica is read-only; refresh window 02:00–04:00 UTC; their DBA gates schema changes."*

---

## 4. Data quality findings

*Populated in Phase 3 (`sources_quality`). One row per finding. Each finding has an owner — the person responsible for the remediation, not who raised it.*

| DQ ID | Source | Issue | Severity | Affects user stories | Owner (name, role) | Remediation | Status | Source |
|-------|--------|-------|----------|----------------------|--------------------|-------------|--------|--------|
| DQ-001 | S-001 | _e.g._ 12% of `client_ref` are null; appears to be test data | high | US-014, US-022 | Jane Smith (business) + John Doe (technical) | Exclude where `is_test=true`; raise with custodian to backfill | open | transcript 2026-05-22 00:15:00 |

---

## 5. Conformed (silver) entities

*Populated in Phase 4 (`design_refinement`). The minimum needed for the build-agent handoff — silver is build-team territory, but the **shape** is agreed here.*

```yaml
silver_entities:
  - id: SE-001
    name: ""                          # e.g. "client"
    grain: ""                         # e.g. "one row per client per effective date"
    business_key: []                  # e.g. [client_ref]
    scd: ""                           # none | scd1 | scd2 | scd6
    dedup_rule: ""                    # plain-English rule
    data_owner:                       # accountable for the conformed entity
      name: ""
      role: ""
      email: ""
    sources: [S-001]
    expected_row_count_range: ""
    sensitivity: ""                   # public | internal | confidential | restricted
    status: draft
    source:
      - type: questionnaire
        ref: ""
      - type: transcript
        sharepoint_url: ""
        timestamp: ""
        quote: ""
    linked_decisions: []
```

---

## 6. Fact × Dimension × Metric matrix

*The **headline deliverable**. Metric rows are seeded in Phase 1 from user stories, then sharpened through Phase 4. Each fact is its own subsection so the matrix stays readable as it grows.*

### Fact: f_<name>

- **Grain:** _e.g._ one row per (adviser, product, month)
- **Source silver entities:** SE-001, SE-004
- **Conformed dimensions:** d_date, d_adviser, d_product, d_sales_team
- **Fact owner:** _e.g._ Jane Smith, Head of Sales

#### Metrics

| Metric ID | Metric | Variations | Definition | Used by stories | Placement | Metric owner | Status | Source |
|-----------|--------|------------|------------|-----------------|-----------|--------------|--------|--------|
| M-007 | AUM | spot, MoM, YTD, FYTD, CY, PY-comparable | sum(position.market_value) at month-end | US-014, US-022 | Page 1 — "Adviser Scorecard" tile (top-left) | Jane Smith | draft | transcript 2026-05-14 00:42:15 |
| M-009 | AUM growth | MoM %, YTD %, FYTD %, vs PY % | (M-007 current − M-007 prior) / M-007 prior | US-014 | Page 1 — sparkline beside M-007 | Jane Smith | draft | _same as M-007_ |

> **Variations** are listed comma-separated when they share definition and placement. If a variation needs its own definition or independent placement, promote it to its own row (e.g. `M-007a`, `M-007b`).

### Fact: f_<next>

*(repeat the block per fact)*

---

## 7. Dimensions

*Conformed across facts. Populated late Phase 3 / Phase 4.*

| Dim ID | Name | Grain | SCD | Source silver entity | Data owner | Status | Source |
|--------|------|-------|-----|----------------------|------------|--------|--------|
| D-001 | _e.g._ d_client | One row per (client, effective range) | SCD2 | SE-001 | Jane Smith, Head of Sales | draft | Q5.4 |

---

## 8. Non-functional requirements

*Populated across phases as constraints emerge. Each NFR has an owner — the person accountable for verifying the target is met.*

| NFR ID | Category | Requirement | Target / threshold | Owner | Status | Source |
|--------|----------|-------------|--------------------|-------|--------|--------|
| NFR-001 | SLA | Daily refresh complete by | 07:00 UK weekdays | Ops Lead | draft | Q7.1 |
| NFR-002 | Retention | Bronze raw data retained | 7 years | Compliance | draft | Q6.3 |
| NFR-003 | Sovereignty | All data resident in | UK South | Compliance | draft | Q6.2 |

---

## 9. Open questions and contradictions

*Surfaced by the discovery agent across phases. `Owner` here means who's resolving it, not who raised it. Each item is also tagged with the phase it must be resolved in (or before).*

| OQ ID | Question / contradiction | Surfaced from | Phase to resolve in | Owner | Status |
|-------|--------------------------|---------------|---------------------|-------|--------|
| OQ-001 | _e.g._ Questionnaire says one source system; transcript references "the legacy Oracle box" — which is canonical? | Q4.1 vs transcript 2026-05-14 00:42:15 | sources_quality | Maria | open |

---

## 10. Decision log (summary index)

*Authoritative records live in `../03-decisions/records/`. This index is regenerated by the agent on every catalog update.*

| Decision ID | Title | Status | Date decided | Approver | Affects |
|-------------|-------|--------|--------------|----------|---------|
| D-0001 | _e.g._ Deduplicate clients to primary adviser | approved | 2026-05-15 | Jane Smith | SE-001, M-007 |

---

## 11. Change log

| Date | Change | By | Triggered by |
|------|--------|------|--------------|
| 2026-MM-DD | Initial draft from questionnaire response | Discovery agent | 00-intake/responses/2026-05-15-kickoff.md |
