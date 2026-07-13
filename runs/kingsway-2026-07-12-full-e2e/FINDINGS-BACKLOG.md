# Kingsway e2e eval — findings as ticket-ready backlog items

Source: live full-pipeline trial 2026-07-12 (see EVALUATION.md for narrative).
Each entry is written to paste straight into ADO. Suggested epic grouping:
**A. Pipeline integrity**, **B. Modelling depth**, **C. Operational hardening**,
**D. Platform/infra**. Evidence paths are relative to the
`fabric-data-platform-agents` repo, branch `test/kingsway-full-e2e`.

---

## Epic A — Pipeline integrity (the discovery→modelling→build chain)

### A1. CatalogMaintainer drops all structural catalogue sections — CRITICAL
**Type:** Bug. **Suite:** discovery.
The extractor emits sources / silver_entities / dimensions / facts /
data_quality_findings / metrics / NFRs, but `apply_proposals` never writes
them: produced catalogues score 0/33 structural items vs golden on BOTH
gpt-4o and gpt-5.4 (model-independent).
*Evidence:* `web/data/runs/kingsway-2026-07-12-discovery-gpt54/report.json`
(eval.sections all `matched: 0`); produced catalogue alongside it.
*Accept:* discovery e2e scores >0 matched in every structural section;
golden-diff regression in CI via `dp-eval catalog`.

### A2. No cross-artifact consolidation in discovery — CRITICAL
**Type:** Bug/feature. **Suite:** discovery.
31 UCs / 78 stories produced vs golden 2 / 9 (gpt-5.4; 25/57 on gpt-4o — a
stronger model fragments MORE). Every artifact's mentions become new items;
nothing merges or links repeat mentions of the same requirement.
*Accept:* re-running the 7-artifact Kingsway intake converges to ≤5 UCs with
citations accumulated onto the same items.

### A3. Stage starvation gates (fail loudly on empty input) — HIGH
**Type:** Feature. **Suite:** all.
Modelling fed the (defective) discovery catalogue produced an empty logical
model, 0 mapping files, every stage `success=True`. No stage validates its
input is non-trivial.
*Evidence:* `web/data/runs/kingsway-2026-07-12-modelling-from-discovery/report.json`.
*Accept:* Modeller/Mapper/Planner FAIL (not succeed-empty) when catalogue has
0 sources / 0 facts; discovery workflow warns when a stage emits 0 items.

### A4. Modelling→build mapping contract broken (silver docs unparseable) — CRITICAL
**Type:** Bug/contract. **Suites:** modelling + build.
SourceToTargetMapper's silver outputs are *design docs* with no Field Mapping
table; build's MappingParser rejects them ("Empty mapping spec... no
field-level specifications"). The two suites disagree on the artifact they
share. Gold docs parse; silver docs cannot drive a build — silver YAMLs are
hand-authored today (as on Meridian).
*Evidence:* first run of `scripts/run_kingsway_build_e2e.py` (build log,
parse_mapping_failed on pos_order); hand-authored fallback in
`fabric-data-platform-demos` branch `test/kingsway-retail-e2e`,
`retail/design/yaml-authored/`.
*Accept:* Mapper emits silver docs with the field-mapping table MappingParser
requires; round-trip test: mapper output → MappingParser → ConfigGenerator
produces valid YAML for all 7 Kingsway silver entities.

### A5. Physical-name grounding in mapper lineage — HIGH
**Type:** Bug. **Suite:** modelling.
Mapping docs cite `bronze.merlin.product`; the physical table is
`bronze_product_master.products`. The mapper names lineage from catalogue
slugs even though profiles carry real table names. Gold docs also disagree
with silver routing dirs (`silver.pos.*` vs `silver/vista/`). A manual
correction pass was required before build could run.
*Evidence:* diff `retail/design/mapping-as-produced/` vs
`retail/design/mapping/` on the demos branch.
*Accept:* lineage refs in emitted docs resolve against profiled schemas
(source_system slug + physical table), verified in the modelling e2e.

### A6. Engagement-level orchestrator (catalog → model → mappings → tickets) — HIGH
**Type:** Feature. **Suite:** new.
Nothing chains the suites; the eval's runner scripts played human glue.
*Accept:* one workflow/CLI (`dp-agents engagement run`?) drives
discovery-approved catalogue → modelling → planning proposal, with A3 gates
between stages and artifacts persisted per stage.

### A7. Source-binding step (catalogue source → connector) — MEDIUM
**Type:** Feature. **Suite:** modelling.
No mechanism binds S-00x catalogue sources to actual connectors/tables/FK
hints; eval did it by keyword matching. Natural home: load-manifest-style
config or Fabric metadata discovery feeding SourceProfiler.

---

## Epic B — Modelling depth

### B1. Cross-source referential profiling — HIGH
**Type:** Feature. **Suite:** modelling/profiling.
Referential checks only see tables inside one connector, so cross-source
orphan FKs are structurally undetectable — which includes the fixture's two
most business-critical planted defects (phantom SKUs DQ-003, missing store
DQ-004: `order_lines.sku ∖ products.sku = {KW-0817,0823,0844}`,
`orders.store_id ∖ stores.store_id = {ST-0011}`).
*Accept:* profiler accepts multi-connector hint sets and reports orphans
across sources; Kingsway modelling e2e finds DQ-003 + DQ-004.

### B2. Profiler detection classes: duplicate NKs, domain violations, low-rate nulls — MEDIUM
**Type:** Feature. **Suite:** modelling/profiling.
Planted-DQ score is 2/7: only high-null-rate findings fire. Missing
detectors: duplicate natural keys (DQ-002, 3 dup SKUs), negative/domain
violations (DQ-005a, 38 negative qty rows), clustered low-rate nulls
(DQ-005b, one store-day). Candidate-key stats already exist — the findings
just aren't derived.
*Accept:* Kingsway modelling e2e planted-DQ ≥ 6/7 without prompt changes
(deterministic detectors + narration overlay).

### B3. Design emits stages the engine doesn't implement (SCD2) — MEDIUM
**Type:** Contract. **Suites:** modelling + engine.
Silver design docs specify `scd_history`; DeltaGen registers only
`dedupe_latest` / `log_duplicates` / `log_nulls` / `check_duplicates`. Either
implement an SCD2 stage plugin or make the designer capability-aware.
*Accept:* every stage kind the Mapper can emit maps to a registered plugin
(validated in tests), or is flagged `unsupported` in the doc.

### B4. Planner dedupes conformed dimensions across epics — LOW
**Type:** Bug. **Suite:** planning.
d_store / d_product / d_date get Build + DQ tasks under BOTH epics → live
duplicates in ADO now (58254/58255/58258 vs 58276-58278).
*Accept:* conformed dims get one Build task, referenced by both epics.

---

## Epic C — Operational hardening

### C1. Model routing: hardcoded gpt-4o defaults silently override deployment — HIGH
**Type:** Bug. **Suite:** core/backends + discovery.
Every discovery agent sets `_DEFAULT_MODEL="gpt-4o"` and
`AzureOpenAIBackend` honours any agent-passed `gpt-*` over
`AZURE_OPENAI_DEPLOYMENT` — the 2026-07-10 "gpt54" run actually ran gpt-4o.
Worked around via `config/settings.yaml` agent pins on the eval branch.
*Accept:* deployment env wins unless agent model is explicitly configured;
run reports include the RESOLVED model per agent (not backend name only).

### C2. 429/rate-limit retry with backoff in AzureOpenAIBackend — MEDIUM
One design-review ingestion lost catalog-maintain to a 429; workflow carried
on silently (surfaced only in the artifact log).
*Accept:* bounded exponential backoff on 429/5xx; run report marks degraded
artifacts prominently.

### C3. ADOIntegrator hardcodes work-item state names — LOW
Escalation tried `State='In Progress'`, invalid in this project's process
template (`AzureDevOpsServiceError`). Discover valid states per work-item
type or make states configurable.

### C4. foundry_claude backend unwired on merged branches — LOW
`get_backend("foundry_claude")` raises NotImplementedError on the eval
branch even though `feature/foundry-claude-backend` exists; and
`ai-colleagues` still has no Claude deployment (OpenAI models only). Merge
the backend + deploy a Claude model to live-validate.

---

## Epic D — Platform/infra

### D1. Executor lakehouse binding (FIXED on eval branch, needs PR + test) — HIGH
Git-synced notebooks carry placeholder ids in committed metadata; Executor
ran templates without `executionData.configuration.defaultLakehouse` →
"LakehouseWorkspaceId is not a valid GUID: 00000000-...". DebugEngineer
correctly couldn't fix an infra failure (Loop B did 3 futile LLM iterations
≈70s — consider classifying non-YAML failures as non-retryable).
*Fix:* commit `14bda58` on `test/kingsway-full-e2e`. Needs unit test +
PR to main; consider the Loop B fast-fail as a sub-ticket.

### D2. Runbook automation (provisioning driver) — MEDIUM
`scripts/provision_kingsway_stack.py` scripts the DEPLOYMENT_RUNBOOK end to
end (workspaces, git connect, uploads, env publish, bronze run, shortcuts).
Two Fabric API quirks worth folding back into the runbook: job POST needs
`?jobType=RunNotebook`; `defaultLakehouse` binding requires `name` (id alone
→ "DefaultLakehouse: missing name").

### D3. Eval dashboard: stage-aware scorecards (DONE on eval branch) — merge
`web/build.py` now renders modelling-stage scorecards (planted-DQ table, key
verification, per-agent stages) alongside discovery runs; build-stage
scorecard next once tonight's run report lands.

---

*Filing note:* I can create these in ADO (tagged, under an "Agent platform
hardening" epic) on request — they deliberately were NOT auto-filed.

### D4. Config drift: agent-framework defaults vocabulary vs engine defaults — MEDIUM
**Type:** Contract. **Suites:** build (ConfigGenerator) + engine.
The agents repo `config/settings.yaml` `yaml_defaults.columns` teaches
`default_integer` / `default_timestamp` / `default_boolean`; the engine's
`silver_defaults.yaml` defines only `default_string/int/decimal/date`. A YAML
using the framework's vocabulary dies at macro expansion
("Could not resolve '${defaults.columns.default_timestamp}'"). Found live on
Kingsway silver; patched in the engagement defaults copy.
*Accept:* one shared defaults contract (engine file is source of truth;
framework vocabulary generated from it or validated against it in CI).

### D5. silver/gold templates assume pre-created target schemas — LOW
**Type:** Bug/docs. **Suite:** engine/platform.
`saveAsTable("pos.pos_order")` fails with SCHEMA_NOT_FOUND on a fresh
lakehouse — bronze-ingestion creates its schemas, silver/gold templates
don't. Meridian worked because schemas pre-existed. Either template does
`CREATE SCHEMA IF NOT EXISTS` on the target schema, or the deployment
runbook gains an explicit schema-creation step (scripted in the eval via
one-off `_setup-schemas-*` notebooks).

### D1 addendum — environment binding
The Executor fix needs BOTH bindings: `defaultLakehouse` (with `name`) AND
`environment` — an unbound session runs the bare default env and the engine
dies on `ModuleNotFoundError: pydantic`. Fixed in the same branch
(`fix(build): Executor also binds the layer's published environment`).
Diagnosis method worth keeping: `scripts/diag_kingsway_silver.py` replays the
template phase-by-phase and writes the first traceback to
`Files/diag/last-error.txt`.

### A4b. Fact join graph not parseable as authoritative join keys — HIGH
**Type:** Contract. **Suites:** modelling + build.
On gold FACTS the generated YAML had "all joins with empty conditions":
the modelling docs' `#### Join Graph` section (consolidate/lookup lines) is
not the format MappingParser extracts "authoritative join keys" from, so
ConfigGenerator gets no conditions and emits empty joins that validation
rejects 4×. Dimensions (single-source) dodge this; every multi-source fact
hits it.
*Accept:* MappingParser parses the mapper's Join Graph lines into the
authoritative join-keys block; f_sales_line validates with populated
conditions on the Kingsway e2e.

### B5. DebugEngineer never sees the notebook's Spark error — MEDIUM
**Type:** Feature. **Suite:** build.
Loop B feeds DebugEngineer the job-level failure
(System_Cancelled_Session_Statements_Failed) but not the driver/cell
traceback, so it regenerates the same YAML 4× (seen on d_date: engine can't
run the LLM's generated-calendar YAML; the actual Spark error never reached
the loop). Observer/Executor should fetch run details (or the diag-notebook
trick: write traceback to Files/) and pass them into the debug prompt.

### D6. Non-idempotent rebuild: FULL_LOAD drops the table before the new build is proven — HIGH
**Type:** Bug. **Suites:** engine + build.
The template does `DROP TABLE IF EXISTS` on FULL_LOAD, then builds. When the
build then fails, the PREVIOUS good table is gone (live: v6 built
dimension.d_channel with 2 verified rows; the v7 rebuild's YAML crashed in
Spark and the table no longer exists). Write to a staging location and swap,
or only drop after a successful dataframe build.

### C5. ConfigGenerator is non-deterministic run-to-run — MEDIUM
**Type:** Reliability. **Suite:** build.
Same mapping doc, same prompt: v6's d_channel YAML validated and built; v7's
regeneration produced a YAML that failed in Spark 4×. Temperature/seed
control, YAML caching keyed on doc hash (reuse a previously-validated YAML
instead of regenerating), or persist validated YAMLs to the repo as the
artifact of record (they ARE routed to datalake/inputs — reuse on rebuild
via --from-yaml semantics).

### D7. Stage-plugin mechanism silently skips unregistered plugins — HIGH (confirmed at source)
**Type:** Bug (engine). `PlanBuilder._invoke_stage_plugin`: unknown plugin →
`logger.warning(...); return df`. `dedupe_latest` is only a docstring example
— it is NOT registered in the shipped engine — so every dedupe stage tonight
passed rows through untouched, invisibly: silver product kept the 3 planted
duplicate SKUs (DQ-002), they propagated into d_product, and f_sales_line
fanned out to 754 rows (645 expected). The planted defect the platform is
supposed to catch sailed through BECAUSE of this bug — a data-corrupting
silent failure. Fix: unknown stage plugin = hard PlanBuilderError; ship the
referenced plugins (dedupe_latest et al.) in the engine's registry; DQ check
kind `grain-unique` would also have caught the fan-out at build time.
Workaround used: engine-native window+filter dedupe (product.yaml on branch
test/kingsway-retail-e2e).

### C6. ADOIntegrator PR commits: wrong engagement path + non-idempotent add — MEDIUM
**Type:** Bug. **Suite:** build.
The opened PR (fabric-data-platform-demos 26679) committed the Kingsway YAML
under `asset-management/datalake/inputs/gold/fact/` — the Meridian
accelerator's folder — instead of the engagement's `retail/` tree: the PR
path derivation ignores REPO_PATH's engagement subdirectory. And the rebuild's
second PR attempt failed with "path ... already exists" because the commit
uses git 'add' rather than add-or-edit (non-idempotent on retry/rebuild).
*Accept:* PR file paths derive from the engagement repo root; changeType
picks edit when the file exists on the target branch.

---

## Addendum 2 — second-pass sweep (things observed but not yet formalized)

### B6. ConfigGenerator builds skeleton dimensions — attributes dropped — HIGH
The LLM-built d_store and d_customer contain ONLY surrogate + natural key
(2 columns each). The mapping docs list the full attribute sets (store name,
region, format; customer names, loyalty, opt-in). A BI user gets a star
schema they cannot slice — every dashboard needs the attributes. Validation
passed because nothing checks doc-columns ⊆ yaml-columns.
*Accept:* validator cross-checks generated columns against the mapping doc's
field table; Kingsway d_store carries ≥5 attributes.

### B7. UNKNOWN sentinel members are never materialized — HIGH (correctness)
The design (and decision D-0005: UNKNOWN-customer sentinel for guest
checkouts) specifies UNKNOWN fallback members in every dimension; facts
default FK columns to 'Unknown'. But no dim carries an UNKNOWN row
(d_customer = 120, not 121), so the 64%-guest order lines and the phantom-SKU
lines have FKs that join to NOTHING — inner-join BI models silently drop
them. The fixture's D-0005 story is half-implemented.
*Accept:* dim builds seed sentinel members; fact FK fallthrough rate becomes
measurable (ties to the existing sentinel_rate DQ check).

### C7. uuid() surrogate keys are non-deterministic across rebuilds — MEDIUM
LLM-generated d_store used uuid() per row (seen in FK values). Any dim
rebuild re-keys every row, orphaning previously-built facts. The stable idiom
(md5(natural key), as in Meridian and the fallback YAMLs) must be enforced,
not hoped for — a validator rule, not a prompt suggestion.

### C8. Zero cost/latency/token accounting — MEDIUM
Nobody can answer "what did this engagement cost?" Observed tonight:
gpt-5.4 discovery ≈ 20 min vs gpt-4o ≈ 4.5 min for identical input; each
Loop A/B retry burns ~2 min of LLM validation; a failed table costs ~10-17
min. No tokens, calls, or per-agent latency are recorded in run reports.
*Accept:* AgentRuntime accumulates per-agent tokens/calls/duration into
every run report; dashboard shows cost per run.

### C9. Reconciler silently skips when no spec/control table exists — LOW
`recon_control_table_unavailable` warning, step reports ✓ success. Same
silent-degrade family as A3/D7: a control that cannot run should say
SKIPPED loudly in the workflow result, not pass.

### A8. No dependency-aware build scheduling — MEDIUM
Dims-before-facts ordering lived in the eval harness's table list, not in
the system. The backlog has the knowledge (Build d_store blocks Build
f_sales_line) but work items carry no ordering, and resolve_dependencies
only gates gold→gold at run time (fails the fact AFTER ~10 min of LLM work
rather than scheduling it later).
*Accept:* planner emits predecessor links; a batch runner topologically
orders Build tickets.

### E1. Eval harness blind spots — MEDIUM (harness)
Golden references exist only for discovery (catalogue) + modelling planted-DQ.
Missing: golden mapping YAMLs (build output is only count-checked, not
schema/expression-checked), golden backlog (planning scored by eyeball),
measure-value checks (e.g. golden net-revenue total for the fixture — would
have caught the 754-row fan-out arithmetically), and DQ-log assertions
(log.silver_dq_* content never verified).

### E2. Surfaces this trial did NOT exercise — document to avoid overclaiming
Foundry webhook + coordinator (ADO-triggered runs), Teams bot, HITL approval
gates (HITL_REQUIRE_APPROVAL), bug_fix + plugin_development workflows,
incremental/watermark loads (everything ran FULL_LOAD overwrite), semantic-
model deployment (the mapper's DAX sections dead-end — nothing consumes
them), log-layer orchestrator + observability lakehouse, multi-workspace
pool leasing (AGENT_USE_CURRENT_WORKSPACE=1 bypassed the pool table), and
foundry_claude live calls. Each is either a follow-up trial or a roadmap
item — none can be claimed as tested from tonight.

### E3. DeltaGen engine needs its own conformance eval + capability manifest — HIGH (engine)
**Type:** Feature (engine). **Repos:** delta-gen (canonical) + vendored copies.
The agents now have goldens and planted defects; the ENGINE has nothing
equivalent — which is exactly how a silently-skipped plugin (D7) corrupted
data undetected, and why the LLM's generated-calendar YAML could crash with
no contract to validate against. Proposal:
1. **Conformance suite**: fixture YAMLs exercising every capability (stage
   modes, joins, filters, temporary columns, generated sources, each
   registered plugin, SCD2 writer policy, incremental/watermark) against
   tiny known inputs → golden outputs. Tonight's failing YAMLs are the first
   test cases free of charge: the d_date generated-calendar crash, the
   dedupe-plugin no-op pair (plugin vs window+filter), the SCD2-stage reject.
2. **Capability manifest**: a machine-readable list of registered plugins /
   supported stage kinds / policy options, shipped with the engine — the
   Mapper and ConfigGenerator validate designs against it (closes B3
   properly) and PipelineValidator can reject unsupported constructs
   BEFORE burning Loop A attempts.
3. **Vendoring guard**: demos `datalake/libs` and delta-gen-template vendor
   engine snapshots; a drift check (hash or version stamp) so engine fixes
   provably propagate — otherwise D7's fix lands upstream and the platforms
   keep running the broken copy.
