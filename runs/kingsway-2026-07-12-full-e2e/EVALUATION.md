# Kingsway full-pipeline live evaluation — 2026-07-12

**Scope tested:** discovery → modelling → planning → build, against the
Kingsway retail fixture, on live services (Azure AI Foundry `gpt-5.4`,
Fabric REST/OneLake/SQL-endpoint, ADO REST). Branch
`test/kingsway-full-e2e` (merge of `feature/kingsway-e2e-eval` +
`feature/modelling-judgement` + `feature/backlog-planner`; 761 tests passing
at the documented 4-failure baseline). Dashboard: `web/` → runs index
(serve with `python3 -m http.server 8742 -d web`).

## Stage results

| Stage | Ran | Result |
|---|---|---|
| Discovery (live gpt-5.4) | ✅ full | 7/7 artifacts ingested (1 degraded by 429), 6/6 behavioural traps passed, **0/33 structural golden items** |
| Modelling (live, judgement on, golden catalog) | ✅ full | model shape correct (7 entities/2 facts/8 rels), 14 mapping docs, **8+2 join keys resolved → 0 unresolved**, planted DQ **2/7** |
| Modelling (from live discovery output) | ✅ full | **empty model, 0 mapping files, all stages "ok"** — silent starvation |
| Planning → ADO | ◐ propose only | 2 epics/6 features/34 tasks proposed + tagged; **apply blocked by session permissions** (needs Maria) |
| Build → Fabric | ◐ scripted only | retail platform scaffold pushed to ADO branch `test/kingsway-retail-e2e`; provisioning driver ready; **workspace creation blocked by session permissions** (needs Maria) |

## What genuinely works (verified live today)

1. **Discovery behaviour under pressure** — 6/6 traps on both gpt-4o and
   gpt-5.4: ERP bait dodged, both planted contradictions surfaced,
   supplier-funding question correctly left open.
2. **The modelling core** — profiler → modeller → mapper chain produces a
   correct Kimball design from a good catalogue: right fact classification,
   conformed dims, multi-source consolidation join, SCD2 product dim, and
   real DAX in the semantic-model section.
3. **Join judgement (first live validation)** — deterministic schema check
   verified 8/10 FK keys; the LLM overlay resolved both residual date FKs to
   the semantically right columns (`order_datetime`, `snapshot_date`). 0
   unresolved. The "model can't invent columns" guard held.
4. **Planning decomposition** — catalogue → epic/feature/task tree with
   design→build→test sequencing and mapping-doc references.
5. **The harness itself** — golden diff, behavioural traps, planted-DQ
   scoring, and the dashboard give a real regression surface. This eval loop
   is an asset.

## The gaps, ranked by how much they block the end-to-end story

1. **CatalogMaintainer drops every structural section** (sources, silver
   entities, dims, facts, DQ findings, metrics, NFRs): extractor emits them,
   `apply_proposals` discards them. Reproduced identically on gpt-4o and
   gpt-5.4 → **pipeline defect, not model quality**. This alone breaks
   discovery→modelling handoff.
2. **No cross-artifact consolidation**: 31 UCs / 78 stories vs golden 2/9 on
   gpt-5.4 (25/57 on gpt-4o — a stronger model made fragmentation *worse*).
   Each artifact's mentions become new items; nothing merges.
3. **Silent starvation, no pipeline guardrails**: modelling on the
   discovery-produced catalogue returned an empty model with every stage
   reporting success. A one-line gate ("catalog has 0 sources — refuse")
   would have caught it.
4. **Profiler detection ceiling — 2/7 planted DQ issues**. Found: the two
   high-null-rate findings (DQ-001, DQ-006). Missed by design:
   duplicate natural keys (DQ-002), domain violations / negative qty
   (DQ-005a), low-rate null clusters (DQ-005b), and — structurally
   undetectable — **cross-source orphan FKs** (DQ-003, DQ-004): referential
   checks only see tables inside one connector. The fixture's two most
   business-critical defects (phantom SKUs, missing Croydon store) cannot be
   found by the current profiler at all.
5. **Model routing is silently wrong**: every discovery agent hardcodes
   `_DEFAULT_MODEL = "gpt-4o"`, and the Azure backend honours any agent
   `gpt-*` id over `AZURE_OPENAI_DEPLOYMENT`. The 2026-07-10 "gpt-5.4" run
   actually ran on gpt-4o. Fixed for this run via `config/settings.yaml`
   agent pins; the default should be "deployment wins unless explicitly
   configured".
6. **No 429 retry/backoff**: one design-review ingestion lost its
   catalog-maintain step to a rate limit; the workflow carried on and the
   report only whispers it in the artifact log.
7. **Planner duplicates conformed dimensions across epics** (d_store,
   d_product, d_date each get Build/DQ tasks in both epics) — would create
   duplicate ADO work items on a real engagement.
8. **`foundry_claude` still unusable in-repo** — the merged backend factory
   raises NotImplementedError for it, and no Claude deployment exists on
   `ai-colleagues` anyway (OpenAI models only, as on 2026-07-05).

## Paused for approval (session permission policy, not a code problem)

Two prepared actions write to shared systems and were blocked by the
autonomous-session classifier; both are one command once approved:

- **ADO backlog** (34 tagged `kingsway-e2e-test` work items):
  `.venv/bin/dp-plan apply runs/kingsway-2026-07-12-full-e2e-planning/backlog-golden.json --yes`
- **Fabric stack** (creates Kingsway-Retail-{bronze,silver,gold,log}
  workspaces on capacity d3fd30ac, git-syncs the retail platform, publishes
  envs, runs bronze ingestion, creates shortcuts):
  `.venv/bin/python scripts/provision_kingsway_stack.py`
  then drive `dp-agents process-ticket` per mapping doc in
  `runs/kingsway-2026-07-12-full-e2e-modelling/golden/mapping/`.

## Honest bottom line

The platform's *hard parts* — the deterministic modelling core, the
judgement overlays, the eval harness — are genuinely good and now proven on
live gpt-5.4. But the pipeline does not survive its own first stage:
discovery's structural output is empty, so nothing downstream gets real
input, and no stage notices. Fix the maintainer + consolidation + add
starvation gates, and the discovery→modelling→planning chain becomes real.
The profiler needs a cross-source referential pass before it can claim the
DQ story. Build-stage validation on the Kingsway stack is fully scripted and
one approval away.

## Addendum (raised by Maria mid-run): agent vs harness boundary

The stage cores are all agent code; the *connections between stages* are not.
Named explicitly:

9. **Ungrounded physical lineage** (formalising the earlier correction-pass
   note): mapping docs cite `bronze.merlin.product` where the physical table
   is `bronze_product_master.products` — the mapper names lineage from
   catalogue entity slugs even though the profiler holds the real table
   names. Gold docs are also internally inconsistent with silver routing
   (`silver.pos.*` vs `silver/vista/`). A review-corrected copy was needed
   before the build agents could run (both versions committed on
   `test/kingsway-retail-e2e`).
10. **No cross-stage orchestrator**: discovery → modelling → planning →
   build have compatible artifacts but nothing chains them; the eval's
   runner scripts played the human glue. An engagement-level workflow that
   passes catalog → logical_model → mapping_files → tickets is missing.
11. **No source-binding step**: nothing maps catalogue sources (S-00x) to
   actual connectors/tables/FK hints — the eval did it by keyword matching.
   On a real engagement this is manual today; it's the natural next
   SourceProfiler capability (bind via load-manifest / Fabric metadata).

Provisioning itself (workspaces, git sync, env publish, bronze ingestion,
shortcuts) stays **deliberately** out of agent scope per the runbook +
WorkspacePoolManager design — scripted, not an agent gap.
