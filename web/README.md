# `web/` — the Data Platform Agents site

**One site, one entry point** (`index.html`), everything connected: platform
documentation → engagement catalogues → agent runs scored against goldens.
Vendor-neutral modern theme; all tokens centralized in `brand/theme.css`.

```
web/
├── brand/            # THE design system: theme.css tokens + logo/favicon
├── shared/site.css   # shared shell: topbar, hero, cards, tables
├── index.html        # ⌂ Overview — ops landing (generated)
├── platform/         # DOCS: generated hub + per-suite pages (from the repo
│                     #   READMEs, cannot drift) + authored discovery deep-dive
├── engagements/      # generated hubs: LIVE catalogue first + golden + runs
├── runs/             # generated run scorecards + index
├── data/runs/<id>/   # committed run artifacts: report.json + produced-catalog.yaml
├── data/site-data.json  # the collected operational model (future-service contract)
├── catalog-explorer/ # the reusable catalogue renderer (render.py + assets)
└── build.py          # ONE build — collect → site-data.json → render all pages
```

## Build the site

```bash
python web/build.py     # regenerates home, engagements/, runs/ from sources
```

Sources of truth: `examples/engagements/<name>/` (fixtures + goldens) and
`web/data/runs/<run-id>/` (run reports from e.g.
`scripts/run_kingsway_discovery_e2e.py`). To publish a new run: copy its
`run-report.json` to `web/data/runs/<id>/report.json` (plus the produced
catalogue as `produced-catalog.yaml` if you want it browsable) and re-run
`build.py` — it appears on the runs index, the engagement hub and the home
page automatically.

**How it connects:** a run scorecard links to its engagement hub, the golden
catalogue, and the *produced* catalogue — both rendered through the same
`catalog-explorer/render.py`, so what the agents built is browsable exactly
like the client deliverable. The platform docs page carries the same topbar.

Theming: edit `brand/theme.css` only — every page (including the authored
platform docs and the explorer) consumes those tokens.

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

Edit **`brand/theme.css`** (the Acme palette is the block of CSS variables at the top)
and swap **`brand/logo.svg`**. Both surfaces reskin together — the layouts read semantic
tokens (`--navy`, `--sky`, …) mapped to the Acme values.

## Deploy (Microsoft Fabric static app — preview)

Each surface is a self-contained static folder. To deploy one to a Fabric App, bundle
that surface folder together with `brand/` (e.g. copy `brand/` in beside `index.html`)
and point the static-hosting config at it. Fabric Apps is in preview — a tenant admin
enables it and `rayfin login` is interactive; see the agent docs for the deploy gate.
For an externally shareable client copy, the same files work on any static host.
