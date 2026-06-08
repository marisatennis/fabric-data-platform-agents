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

Consumed by: the discovery agent (produces it), the modelling/mapping agents
(catalogue → models → mapping files), and the catalogue explorer.
