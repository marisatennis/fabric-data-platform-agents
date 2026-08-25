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
├── conversations/    # generated agent transcripts + index (what the agents SAID)
├── data/runs/<id>/   # committed run artifacts: report.json + produced-catalog.yaml
├── data/traces/<id>/ # committed conversation.json — compiled agent transcripts
├── data/site-data.json  # the collected operational model (future-service contract)
├── catalog-explorer/ # the reusable catalogue renderer (render.py + assets)
├── conversation_view.py # renders the conversation pages (icons, timeline, rail)
├── transcript.py     # raw LLM trace → conversation.json (the render contract)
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
catalogue, the *produced* catalogue — both rendered through the same
`catalog-explorer/render.py`, so what the agents built is browsable exactly
like the client deliverable — and, when one was captured, the run's **agent
conversation**. The platform docs page carries the same topbar.

## Capture an agent conversation

The scorecards say *what* a run produced. The conversation says *how* — every
prompt and reply, in workflow order, attributed to the agent that spoke.

Tracing is **off by default**; a run records its conversation only when
`CLAUDE_TRACE_DIR` is set:

```bash
export CLAUDE_TRACE_DIR=/tmp/dp-trace
python scripts/run_kingsway_discovery_e2e.py --out runs/<run-id>

python web/transcript.py $CLAUDE_TRACE_DIR --run-id <run-id> --engagement kingsway
python web/build.py
# → web/conversations/<run-id>.html
```

Use the **same `<run-id>` as `web/data/runs/<run-id>/`** and the scorecard and
the conversation cross-link automatically.

**Who is speaking** comes from `core/trace_context.py`, not from parsing
prompts: the workflow declares the stage (`trace_step(stage="extract", …)`)
and each agent declares itself, so the timeline is attribution, not guesswork.
An agent the styling registry in `transcript.py` has never seen still renders —
it gets a deterministic colour and a default glyph. To give a new agent its own
icon and accent, add it to `AGENTS` there; the one-line role blurb is read
from the agent class's own `description`, so it can't drift from the code.

Payload fields are capped at `transcript.MAX_CHARS` (a discovery prompt carries
a whole VTT) — the page reports the true size and how much it withheld, and the
full payload stays in the trace file.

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
# → http://127.0.0.1:8742/index.html                  overview
# → http://127.0.0.1:8742/runs/index.html             run scorecards
# → http://127.0.0.1:8742/conversations/index.html    agent transcripts
```

Serve the `web/` folder as the root so every page resolves the shared
`brand/` and `shared/` assets.

## Re-theme (colours / fonts / logo)

Edit **`brand/theme.css`** (the Delivery Partner palette is the block of CSS variables at the top)
and swap **`brand/logo.svg`**. Both surfaces reskin together — the layouts read semantic
tokens (`--navy`, `--sky`, …) mapped to the Delivery Partner values.

## Deploy (Microsoft Fabric static app — preview)

Each surface is a self-contained static folder. To deploy one to a Fabric App, bundle
that surface folder together with `brand/` (e.g. copy `brand/` in beside `index.html`)
and point the static-hosting config at it. Fabric Apps is in preview — a tenant admin
enables it and `rayfin login` is interactive; see the agent docs for the deploy gate.
For an externally shareable client copy, the same files work on any static host.
