# `examples/` — shared engagement fixtures

Trial/worked-example outputs used across the agent suite. **These are not a real
engagement's data** — production engagement outputs live in the per-engagement
ADO repo for the life of the project. These exist so the discovery, modelling and
build agents (and the catalogue explorer in `web/`) have a stable, realistic
example to develop and demo against.

```
examples/engagements/<engagement>/
├── requirements-catalog.yaml   # discovery output: the requirements catalogue
├── intake/                     # the client intake questionnaire response
└── decisions/                  # ADR-style decision records
```

- **`meridian/`** — the fictional *Meridian Capital* asset-management engagement
  (mirrors the `asset-management` sector demo in `fabric-data-platform-demos`).
  Its `requirements-catalog.yaml` is what `web/catalog-explorer` renders.
  Discovery *outputs* only — a demo/reference artefact.
- **`kingsway/`** — the fictional *Kingsway Retail Group* omnichannel-retail
  engagement, built to run the pipeline **end to end**: raw discovery inputs
  (transcripts / emails / questionnaire), source-system CSVs with planted DQ
  issues, and a golden `expected/requirements-catalog.yaml` to diff agent
  output against. Two contrasting data products (transaction fact vs
  periodic-snapshot fact) over conformed store/product dimensions. See
  `kingsway/README.md` and its `check_consistency.py`.

Consumed by: the discovery agent (produces it), the modelling/mapping agents
(catalogue → models → mapping files), and the catalogue explorer.
