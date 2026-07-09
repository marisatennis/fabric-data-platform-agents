# `kingsway/` — retail engagement fixture (end-to-end)

Fictional **Kingsway Retail Group** — a UK omnichannel retailer (11 physical
stores + web) — built to run the agent pipeline **discovery → modelling →
build** end to end and score the output against a known-good result. The
sibling `meridian/` fixture is asset-management and discovery-output-only;
this one is retail and carries the **raw inputs, the source data, and the
golden reference**, so every suite has something to chew on.

```
kingsway/
├── discovery-inputs/          # what discovery INGESTS
│   ├── intake/                #   completed questionnaire (schema-valid frontmatter)
│   ├── transcripts/           #   3 Teams-style .vtt meeting transcripts
│   └── emails/                #   3 RFC-5322 .eml messages (incl. two approvals)
├── source-data/               # what profiling/build runs OVER
│   ├── pos/  product_master/  store_master/  inventory/   # 8 CSVs
│   ├── generate_source_data.py   # deterministic generator (seed-pinned)
│   ├── data-dictionary.md         # table → columns, types, keys
│   ├── load-manifest.md           # CSV → bronze.<source_system>.<table>
│   └── planted-dq-issues.md       # ground truth of every planted defect
├── expected/                  # GOLDEN reference the agents are diffed against
│   ├── requirements-catalog.yaml  # validates against discovery/schemas
│   ├── decisions/                 # 5 ADRs (schema-valid, evidence-backed)
│   └── evaluation-notes.md        # how to score a run; traps; hard checks
└── check_consistency.py       # proves the fixture agrees with itself
```

## The scenario in one paragraph

Two deliberately contrasting data products over shared conformed dimensions.
**Product A — sales analytics**: transaction fact `f_sales_line` (one row per
order line; net revenue ex-VAT, units, margin at cost-at-time-of-sale,
markdown), with **SCD2 on product** because the Merlin product master
overwrites prices in place (a real mid-season repricing on 2026-06-10 is in
the data). **Product B — stock**: periodic-snapshot fact `f_stock_snapshot`
(store × SKU × day; on-hand, stockouts, days of cover, shrinkage), whose
days-of-cover metric silently **depends on the sales product**. `d_store` and
`d_product` are conformed across both — the client's one hard demand.

## What makes it a good test

- **Citation-true inputs** — every requirement, metric, source and DQ finding
  in the golden catalogue is quotable verbatim from a transcript cue, email
  body or questionnaire answer (72 citations, machine-checked).
- **Planted DQ issues** (7) that exist BOTH as stakeholder anecdote and in the
  CSVs — orphan store, orphan SKUs, duplicate natural keys, guest-checkout
  nulls, negative/null stock, sparse loyalty. See `planted-dq-issues.md`.
- **Two genuine contradictions** for the contradiction finder (like-for-like
  definition; snapshot timing), one resolved by decision, one by email.
- **A superseded story** (US-001 → US-008) and a **deferred-scope story**
  (US-009, parked by D-0004) to exercise the catalog maintainer.
- **Legitimate quirks that must NOT be flagged** (returns as negative
  quantities, genuine stockouts, the WEB store) — false-positive bait.

## Using it

```bash
# regenerate the CSVs (deterministic; only needed after editing the generator)
python examples/engagements/kingsway/source-data/generate_source_data.py

# prove the fixture agrees with itself (schemas, citations, planted data, links)
python examples/engagements/kingsway/check_consistency.py
```

- **Discovery e2e:** feed `discovery-inputs/` through the intake workflow
  (transcripts → `.vtt` normalizer, emails → `.eml` normalizer, questionnaire
  → frontmatter). Diff the produced catalogue against
  `expected/requirements-catalog.yaml` per `expected/evaluation-notes.md`.
- **Modelling:** point the source profiler at `source-data/` (or load the
  CSVs into the synthetic SQLite fixtures per `tests/modelling/conftest.py`).
  The profiler should recover every row of `planted-dq-issues.md`.
- **Build:** push CSVs to a lakehouse landing zone per
  `source-data/load-manifest.md`; the DQ tests that should fire/pass are
  listed at the bottom of `expected/evaluation-notes.md`.

Consistency rule: `generate_source_data.py`, `discovery-inputs/` and
`expected/` share their facts (store list, SKUs, dates, rates). If you change
one, run `check_consistency.py` — it will tell you what you broke.
