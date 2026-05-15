---
template_version: 0.1
template_type: requirements-catalog
status: draft                              # draft | in-review | approved
feeds_into: delta-gen YAML inputs (sources, silver, gold, business rules)
linked_questionnaire: ../00-intake/responses/<dated-response>.md
linked_decisions_dir: ../03-decisions/records/
---

# Requirements Catalog — <Client / Engagement name>

> **How this document works.**
>
> Every requirement has a stable ID (`R-001`, `R-002`, …) and at least one **source citation** — the questionnaire question, transcript excerpt, or email it came from. No citation, no requirement. A reviewer should be able to verify any line in this doc in two seconds.
>
> Embedded YAML blocks are the **machine-readable handoff to DeltaGen**. Prose around them is for human review. Keep both in sync.

---

## 1. Glossary

Canonical business terms used across the platform. One row per term.

| Term | Definition | Synonyms / aliases | Source |
|------|------------|--------------------|--------|
| _e.g._ Client | A legal entity holding one or more accounts with the firm. Excludes prospects and lapsed accounts. | Customer, Account-holder | Q2.4; transcript 2026-05-14 00:18:30 |
|  |  |  |  |

---

## 2. Source systems

```yaml
# R-source-* — one entry per source system the platform ingests
sources:
  - id: R-source-001
    name: ""                       # e.g. "Salesforce CRM"
    vendor: ""
    business_owner: ""
    technical_owner: ""
    access_method: ""              # api | db-replica | file-drop | export | other
    refresh_cadence: ""            # real-time | hourly | nightly | weekly | on-demand
    volume:
      largest_table_rows: null
      total_gb: null
      annual_growth_pct: null
    change_detection: ""           # full-reload | cdc | modified-date | ledger | other
    contains_pii: null             # true | false
    pii_categories: []             # e.g. [name, dob, financial]
    known_quality_issues: ""
    docs_link: ""
    status: draft                  # draft | confirmed | approved
    source:
      - type: questionnaire
        ref: "Q4.x (S-1)"
      - type: transcript
        sharepoint_url: ""
        timestamp: ""
        quote: ""
    linked_decisions: []           # [D-0007, D-0012]
```

### Notes per source

*(Prose context that doesn't fit the YAML — e.g. "the CRM replica is read-only; refresh window 02:00-04:00 UTC; their DBA gates schema changes")*

---

## 3. Silver-layer entities

The conformed, deduplicated, history-tracked entities that downstream marts will reference.

```yaml
# R-silver-* — one entry per silver entity
silver_entities:
  - id: R-silver-001
    name: ""                       # e.g. "client"
    grain: ""                      # e.g. "one row per client per effective date"
    business_key: []               # e.g. [client_ref]
    scd: ""                        # none | scd1 | scd2 | scd6
    dedup_rule: ""                 # plain-English rule, e.g. "primary record is is_primary=true; ties broken by most recent modified_date"
    sources: [R-source-001]
    expected_row_count_range: ""
    sensitivity: ""                # public | internal | confidential | restricted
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

### Notes per silver entity

*(Anything that doesn't fit the YAML, especially edge cases the dedup rule must handle.)*

---

## 4. Gold-layer star schema

The dimensional model that powers the headline reports. Use this section as the **contract** between the platform team and the reporting/white-labelling team.

### 4.1 Fact tables

| Fact ID | Name | Grain | Measures | Conformed dimensions | Source silver entities | Source citation |
|---------|------|-------|----------|----------------------|------------------------|-----------------|
| R-fact-001 | _e.g._ f_monthly_sales | One row per (client, product, month) | gross_sales, net_sales, fee | d_date, d_client, d_product | R-silver-001, R-silver-004 | Q5.3; transcript 2026-05-15 00:33:10 |

### 4.2 Dimensions

| Dim ID | Name | Grain | SCD | Source silver entity | Source citation |
|--------|------|-------|-----|----------------------|-----------------|
| R-dim-001 | _e.g._ d_client | One row per (client, effective range) | SCD2 | R-silver-001 | Q5.4 |

### 4.3 Diagram

*(ASCII or Mermaid star-schema diagram for the human eye. Optional but recommended.)*

```mermaid
erDiagram
  d_client ||--o{ f_monthly_sales : ""
  d_product ||--o{ f_monthly_sales : ""
  d_date ||--o{ f_monthly_sales : ""
```

---

## 5. Business rules and derivations

```yaml
# R-rule-* — transformations, derivations, filters, exclusions
business_rules:
  - id: R-rule-001
    title: ""                      # e.g. "Exclude internal test accounts from all metrics"
    applies_to: []                 # entity / fact / dim IDs the rule affects
    rule: ""                       # plain-English first; SQL/PySpark snippet optional below
    sql_or_pyspark: |
      -- optional code form
    rationale: ""                  # why this rule exists — useful when revisited
    status: draft
    source:
      - type: transcript
        sharepoint_url: ""
        timestamp: ""
        quote: ""
    linked_decisions: []
```

---

## 6. Non-functional requirements

| NFR ID | Category | Requirement | Target / threshold | Source |
|--------|----------|-------------|--------------------|--------|
| R-nfr-001 | SLA | Daily refresh complete by | 07:00 UK weekdays | Q7.1 |
| R-nfr-002 | Retention | Bronze raw data retained | 7 years | Q6.3 |
| R-nfr-003 | Sovereignty | All data resident in | UK South | Q6.2 |

---

## 7. Open questions and contradictions

> Surfaced by the discovery agent. Each item links to the artifact(s) that prompted it. The consultant owns resolving these in the next meeting.

| OQ ID | Question / contradiction | Surfaced from | Owner | Status |
|-------|--------------------------|---------------|-------|--------|
| OQ-001 | _e.g._ Questionnaire says one source system; transcript 2026-05-14 references "the legacy Oracle box" — which is canonical? | Q4.1 vs transcript 00:42:15 | Maria | open |

---

## 8. Change log

| Date | Change | By | Triggered by |
|------|--------|------|--------------|
| 2026-MM-DD | Initial draft from questionnaire response | Discovery agent | 00-intake/responses/2026-05-15-kickoff.md |
