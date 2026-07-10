# `web/` — Discovery product web surfaces

Two **independent** KPMG-themed static surfaces for the Discovery Agent, kept as
first-class repo assets (not floating one-off HTML). They serve different purposes
and different audiences:

| Folder | Surface | What it is | Audience |
|---|---|---|---|
| `agent-showcase/` | **Agent showcase** | *Knowledge about the agent* — what Discovery does, the pipeline, the sub-agents, guarantees, roadmap | Internal / sales / new joiners |
| `catalog-explorer/` | **Catalogue explorer** | A **rendered engagement deliverable** — the `requirements-catalog.yaml` an engagement produces, as a navigable, searchable site | Consultants + the client |
| `eval-dashboard/` | **Eval dashboard** | The **scorecard of an agent run** — produced catalogue vs golden reference (section diff, behavioural traps, ingestion timeline), rendered from a `run-report.json` (see `scripts/run_kingsway_discovery_e2e.py`) | Internal — engineering + QA |

The showcase is *about the product*. The catalogue explorer is *an output of the product* —
it is generated from any engagement's `requirements-catalog.yaml`, so every engagement gets one.

```
web/
├── brand/                     # SHARED KPMG palette/logo — edit here to reskin BOTH surfaces
│   ├── theme.css              #   colour tokens + font stack (the one file to re-theme)
│   ├── logo.svg               #   swap for the official KPMG logo (keep the filename)
│   └── favicon.svg
├── agent-showcase/
│   └── index.html             # the showcase (self-contained; links ../brand)
└── catalog-explorer/
    ├── render.py              # ← the reusable renderer: requirements-catalog.yaml → explorer
    ├── assets/
    │   ├── explorer.css       #   look (engagement-agnostic)
    │   └── explorer.js        #   behaviour: KPI dashboard, nav counts, search — all compute
    │                          #   client-side from the rendered DOM, so they're generic
    └── index.html             # generated (Meridian worked example)
```

The renderer's **inputs** are the shared engagement fixtures under
`examples/engagements/<name>/` (the discovery agent's outputs — also consumed by
the modelling and build agents), so the catalogue data lives in one place rather
than being duplicated here:

```
examples/engagements/meridian/
├── requirements-catalog.yaml      # ← what the explorer renders
├── intake/2026-05-08-meridian-intake.md
└── decisions/D-000*.md
```

## Render an engagement's catalogue

The renderer needs PyYAML — run it with the repo venv:

```bash
.venv/bin/python web/catalog-explorer/render.py \
    examples/engagements/<name>/requirements-catalog.yaml \
    --questionnaire examples/engagements/<name>/intake/<file>.md \
    --out web/catalog-explorer/<name>.html
```

With no arguments it re-renders the **Meridian** example to `catalog-explorer/index.html`.
Everything in the page — the KPI dashboard (requirements, decisions, open questions,
**key stakeholders**, definition-maturity %), the left navigator with live counts, the
conceptual star schema, the logical ERD (with broken-FK / DQ flags), search and
cross-references — is derived from the yaml. Nothing is hardcoded to one client.

## Preview locally

```bash
python3 -m http.server 8742 --bind 127.0.0.1 -d web
# → http://127.0.0.1:8742/agent-showcase/index.html
# → http://127.0.0.1:8742/catalog-explorer/index.html
```

Serve the `web/` folder as the root so both surfaces resolve the shared `../brand/`.

## Re-theme (colours / fonts / logo)

Edit **`brand/theme.css`** (the KPMG palette is the block of CSS variables at the top)
and swap **`brand/logo.svg`**. Both surfaces reskin together — the layouts read semantic
tokens (`--navy`, `--sky`, …) mapped to the KPMG values.

## Deploy (Microsoft Fabric static app — preview)

Each surface is a self-contained static folder. To deploy one to a Fabric App, bundle
that surface folder together with `brand/` (e.g. copy `brand/` in beside `index.html`)
and point the static-hosting config at it. Fabric Apps is in preview — a tenant admin
enables it and `rayfin login` is interactive; see the agent docs for the deploy gate.
For an externally shareable client copy, the same files work on any static host.
