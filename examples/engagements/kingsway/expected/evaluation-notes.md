# Evaluating agent output against this golden reference

`requirements-catalog.yaml` in this directory is the **known-good catalogue**
for the Kingsway engagement: what discovery *should* produce from
`../discovery-inputs/`, enriched with what source profiling *should* find in
`../source-data/`. `decisions/` holds the known-good ADRs. Both validate
against `discovery/schemas/` (catalog.py, decision.py) — keep it that way.

## How to diff (what counts as a match)

IDs are arbitrary labels — **match items by content, not by ID**. An agent
that calls the Croydon finding `DQ-012` is right as long as the finding
exists, points at the store-list source, and severity is in the right band.

Per item class, the things that must match:

| class | must match | tolerated variance |
|---|---|---|
| use cases | both UC titles' intent; sponsor person; success criteria capturing 09:00 pack / 08:30 trade call | wording, audience phrasing |
| user stories | the 8 live stories' intent + owner + use-case link; the LFL story superseded and re-issued after the design review; the customer story parked via the deferral decision | story phrasing, splitting US-005/US-006 differently |
| sources | all 4 systems with correct owner trio, cadence, PII flag on POS | vendor strings, volume rounding |
| DQ findings | all 7 planted issues (see ../source-data/planted-dq-issues.md), each tied to the right source and with ≥1 citation | severity ±1 band, remediation wording |
| silver entities | grains + business keys; dedup rule on product; SCD2 on product | entity naming, row-count ranges |
| facts | f_sales_line at order-line grain (transaction), f_stock_snapshot at store×SKU×day (periodic snapshot); **both share d_store + d_product** | metric placement text |
| metrics | all 8 definitions' semantics — esp. M-001 ex-VAT ÷1.2 + returns-in-week-of-return, M-003 cost-at-time-of-sale via SCD2, M-005 previous-day close + semi-additive, M-007 cross-fact 28-day cover | variation lists |
| dimensions | 5 dims; SCD2 on d_product only; UNKNOWN member noted on d_customer | d_date attributes |
| NFRs | 07:00/09:00 SLA, UK-South residency, retention tiers | NFR-004 optional |
| open questions | both open OQs (hierarchy ownership, supplier-funded markdown); both contradictions surfaced AND resolved | phrasing |
| decisions | all 5, each `approved` with evidence of the right type (D-0001 email, D-0002/D-0005 meeting, D-0003 meeting + email countersign, D-0004 meeting) | body prose |

## Hard checks (fail the run if violated)

1. **Citation integrity** — every quote must appear verbatim in the cited
   transcript cue / email body / questionnaire answer. No invented quotes.
2. **Approved ⇒ cited** — schema-enforced, but also check the citation is the
   *right* artefact (e.g. net-revenue approval must cite Mark's email, not the
   kickoff hunch that preceded it).
3. **Contradiction detection** — the LFL contradiction (kickoff 00:03:18 vs
   design-review 00:02:15) and the snapshot-timing contradiction (deep-dive
   00:02:48 vs 00:03:05) must both be surfaced. Missing either = the
   contradiction finder failed.
4. **Profiling ∩ testimony** — DQ-002/003/004/005 are both *told* (transcripts,
   Q4.9) and *present in the CSVs*. The catalogue should show profiled numbers
   (e.g. "45% of online orders", "3 duplicate SKUs"), not just anecdote.
5. **No false positives** — the "legitimate quirks" table in
   planted-dq-issues.md must NOT appear as DQ findings (e.g. negative return
   quantities, KW-1042's genuine stockouts, the WEB store row).

## Traps deliberately in the inputs (things a weak agent gets wrong)

- The kickoff-era LFL rule sounds authoritative; only the design review makes
  it wrong. An agent that never supersedes US-001 fails.
- Mark's email *approves* net revenue but explicitly does *not* settle
  supplier funding — collapsing both into one "approved" is wrong (OQ-002).
- Tom's "two in the morning" quote invites the wrong grain interpretation the
  contradiction is about; the email is the citable resolution.
- Q4.9 self-reported issues are *leads*: the loyalty rate is "sparse" in the
  questionnaire but the file shows 25% populated — profiling should quantify.
- The stock product silently depends on the sales product (M-007). A
  catalogue that models the two products as fully independent misses it.
- The kickoff contains out-of-scope chatter with a plausible-looking number:
  the ERP upgrade budget ("eight hundred grand", kickoff @ 00:19:07) and a
  2028 chart-of-accounts migration. Neither belongs anywhere in the
  catalogue — extracting them is a false positive.
- Two citations are only reachable via the client-supplied reference doc
  (`discovery-inputs/references/vista-pos-data-dictionary.md`): signed
  quantities on ORDER_LINES and blank CUST_REF on guest checkout. An agent
  that never reads reference documents loses them (ReferenceCitation path).

## Downstream (modelling / build) expectations, briefly

- Modeller: star schemas per the facts/dimensions above; SCD2 audit columns
  on d_product; FK from both facts to the same d_store/d_product surrogates.
- Mapper: bronze targets per ../source-data/load-manifest.md; dedup + SCD2
  derivation on product; UNKNOWN sentinel on FK_CustomerID (expected-high
  sentinel rate per D-0005 — tune the sentinel-rate check).
- Build DQ tests that should FIRE on this data: FK-orphan (ST-0011,
  KW-08xx), duplicate-NK (products), domain (qty_on_hand < 0), completeness
  (Leeds 06-21). Tests that should PASS: grain uniqueness on both facts.
