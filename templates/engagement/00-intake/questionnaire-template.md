---
template_version: 0.1
template_type: client-intake-questionnaire
fills_into: 02-requirements/requirements-catalog.md
---

# Client Intake Questionnaire

> **For the client:** please answer what you can before our kickoff session. Unanswered questions become discovery topics — that's fine, but every answer here saves a meeting.
>
> **For the agent:** every numbered question has a stable ID (`Q1.1`, `Q2.3a`, …). Use these IDs as `source` citations when populating the requirements catalog.

---

## 1. Engagement context

- **Q1.1** Engagement sponsor (named decision-maker, role, email):
- **Q1.2** Other key stakeholders and what they care about (name, role, "wants to see…"):
- **Q1.3** Target go-live date and any hard external deadlines (board, regulator, fiscal year):
- **Q1.4** Approved budget envelope (range is fine):
- **Q1.5** Named **technical approver** for design decisions (one person who can say yes):
- **Q1.6** Named **business approver** for scope and definitions (one person who can say yes):
- **Q1.7** Escalation path if the named approver is unavailable for >5 working days:
- **Q1.8** For each business area expected to be in scope (e.g. sales, ops, finance, compliance), name the senior business contact who will own and validate user stories from that area. These contacts become the per-story owners in the requirements catalog:
    - Area: __________  Contact (name, role, email): __________
    - Area: __________  Contact (name, role, email): __________
    - Area: __________  Contact (name, role, email): __________

## 2. Business context

- **Q2.1** What is the business doing today that this platform needs to support? (one paragraph)
- **Q2.2** What single decision or report would prove the platform is working? (the "north-star" output)
- **Q2.3** Top 3 business questions the platform must answer:
    - a)
    - b)
    - c)
- **Q2.4** Which line of business / function owns the outcome (finance, sales, ops, compliance, …)?
- **Q2.5** Are there parallel initiatives this platform must align with or depend on? (other programmes, migrations, M&A)

## 3. Current state

- **Q3.1** What does the team use today to answer the questions in Q2.3? (Excel, Power BI, a legacy warehouse, manual reporting, …)
- **Q3.2** What is broken or painful about the current state? (be specific — "month-end takes 3 days", "no single client view", …)
- **Q3.3** Is there a prior data platform / warehouse being replaced? If yes, will it run in parallel or be retired?
- **Q3.4** Existing Fabric / Azure / data tooling already licensed and in use:

## 4. Source systems

> Repeat the block below for **each** source system. Add or remove blocks freely.

### Source S-1

- **Q4.1** Name and vendor:
- **Q4.2** Business owner (who decides what's in it):
- **Q4.3** Technical owner (who can grant access):
- **Q4.4** Access method available to us (API, DB read replica, file drop, ODBC, JDBC, ODBC, export, …):
- **Q4.5** Refresh cadence we can expect (real-time, hourly, nightly, weekly, on-demand):
- **Q4.6** Approximate volume (rows in largest table, total GB, growth rate):
- **Q4.7** How are changes detected (full reload, CDC, modified-date column, ledger, …)?
- **Q4.8** Does it contain PII or other restricted data? (Y/N — and which categories: name, DOB, financial, health, …)
- **Q4.9** Known data quality issues we should expect:
- **Q4.10** Documentation available (schema diagrams, data dictionary, sample data)? Where?

### Source S-2

*(duplicate the block)*

## 5. Reporting and analytics needs

- **Q5.1** Primary audience(s) for the outputs (exec, ops, customer-facing, regulator, internal analytics team):
- **Q5.2** Required output formats (Power BI report, semantic model for self-serve, exported file, API, dashboard embedded elsewhere):
- **Q5.3** Existing reports that must be replicated or replaced? Attach or link:
- **Q5.4** Time grain needed (daily, monthly, point-in-time, history of changes):
- **Q5.5** How far back must historical data go?

## 6. Data governance and sensitivity

- **Q6.1** Data classification scheme in use (internal, confidential, restricted, …) and where this engagement's data sits:
- **Q6.2** Sovereignty / region constraints (must stay in UK, EU, …):
- **Q6.3** Retention policy by data category:
- **Q6.4** Right-to-be-forgotten / GDPR subject access — does the platform need to support these flows?
- **Q6.5** Existing data dictionary / business glossary we should align to? Link:
- **Q6.6** Named **data owner** for each source listed in §4 (if different from technical owner):

## 7. Non-functional requirements

- **Q7.1** Required end-to-end refresh SLA (e.g. "data available by 07:00 UK each weekday"):
- **Q7.2** Availability target (business-hours, 24×7, …):
- **Q7.3** Recovery objectives (RPO / RTO) — or "best-effort" if not formally set:
- **Q7.4** Expected number of concurrent report users:
- **Q7.5** Performance expectations for the headline report (load time, drill-through latency):

## 8. Constraints and non-negotiables

- **Q8.1** Must-use technologies (Fabric capacity X, specific tenant, specific identity provider):
- **Q8.2** Must-NOT-use technologies (e.g. "no third-party SaaS for storage"):
- **Q8.3** Existing standards we must comply with (naming conventions, branching strategy, security baseline):
- **Q8.4** Anything legal/procurement have already told you we can't do:

## 9. Ways of working

- **Q9.1** Preferred channel for ad-hoc questions (Teams, email, ticket queue):
- **Q9.2** Frequency and format of progress reviews (weekly call, fortnightly demo, written report):
- **Q9.3** Who from the client side will be available for working sessions, and roughly how many hours/week?
- **Q9.4** Decision turnaround you can commit to (e.g. "we can confirm decisions within 3 working days of a written summary"):
- **Q9.5** Holidays, freezes, or known unavailability windows in the engagement period:

---

## Submission

- **Submitted by:**
- **Date:**
- **Attachments included** (sample data, existing reports, schema diagrams, prior architecture docs):
