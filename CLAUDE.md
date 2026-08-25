# Working on this repo with Claude Code

Quick-start guidance for future Claude sessions in `fabric-data-platform-agents`.
For deep architecture see `docs/ARCHITECTURE.md`; for the end-to-end story see
`docs/SHOWCASE.md`.

## What this repo is

Multi-agent platform that drives **ADO ticket → built Fabric table → tested PR**
autonomously. Eight agents (`MappingParser`, `ConfigGenerator`,
`PipelineValidator`, `DebugEngineer`, `Executor`, `Observer`, `Reconciler`,
`ADOIntegrator`) plus deterministic helpers (`WorkspacePoolManager`,
`FabricUploader`) orchestrated by `EndToEndTableWorkflow`. Provider-agnostic
backend (Anthropic / Azure OpenAI).

**Repo structure (3 suites over a shared `core/`).** This platform runs the engagement pipeline `discovery → modelling → build`:
- `src/data_platform_agents/discovery/` — requirements catalogue + decisions (built)
- `src/data_platform_agents/modelling/` — the missing middle #56410–13 (skeleton)
- `src/data_platform_agents/build/` — **this CLAUDE.md's focus**: ticket → table → PR. The build agents/workflows/foundry/tools live under `build/` (moved here from the top level in the 3-suite reorg). See the top-level `README.md` and each suite's `README.md`.

## Modelling suite (#56410–13) — how to test it

The modelling suite (SourceProfiler #56411, Modeller #56412, SourceToTargetMapper
#56413) is the bridge `approved requirements-catalog.yaml → mapping .md files`
the build suite consumes. It operates on **catalog files + source tables**, not
Fabric tables — so **it needs no live Fabric and no `az login` to build or test**.

- **Source systems are mocked, not live.** Profiling (#56411) and mapping
  (#56413) query source *schemas/tables*; tests mock these with synthetic
  in-memory SQLite sources via `SqliteSourceConnector` +
  `tests/modelling/conftest.py` fixtures (a CRM shaped like the real thing, with
  planted nulls + an orphaned FK). When a new source shape is needed, **create a
  synthetic table** for it — don't reach for live Fabric.
- **Profiling is deterministic** (`modelling/profiling/`) — null rates,
  cardinality, candidate keys, PII, referential gaps are code, not model output
  (code-enforced invariants, not prompt-only). The LLM is mocked in unit tests
  (the `mock_runtime` fixture).
- **`az login` / live Fabric is only for:** (a) a real end-to-end run through the
  *build* suite (proving the emitted mapping builds a real table), and (b)
  live-validating the `foundry_claude` backend (Claude-on-Azure-Foundry). Neither
  is required to complete or unit-test the modelling agents.

## The 14-step workflow (current main)

`src/data_platform_agents/build/workflows/end_to_end_table.py::execute()`.

1. `parse_mapping` — MappingParser (LLM)  *(skipped when `--from-yaml` set, #56364)*
2. `generate_yaml` — ConfigGenerator (LLM)  *(skipped when `--from-yaml` set)*
3. `validate_schema` — PipelineValidator (LLM)  *(skipped when `--from-yaml` set)*
4. `lint_expressions` — `ExprLint` (deterministic gate)  *(skipped when `--from-yaml` set)*
5. `resolve_dependencies` — `FabricClient` (deterministic gate, gold→gold;
   gold→silver + silver→silver are follow-ups under epic #56291)
6. `lease_pool` — WorkspacePoolManager
7. `route_yaml` — `SilverRouter` (deterministic; writes YAML to
   `datalake/inputs/{layer}/{routing-key}/{name}.yaml` and populates
   `yaml_uploads`, #56292)
8. `upload_yaml` — FabricUploader
9. `run_{layer}` — Executor (template notebook, polled)
10. `observe_{layer}` — Observer
11. `verify_table_built` — `FabricClient` (deterministic gate — currently
    short-circuiting on schema-enabled lakehouses, #56365)
12. `reconcile` — Reconciler (gold only, if spec exists)
13. `open_pr` — ADOIntegrator  *(replaced by `open_pr_skipped` when
    `--skip-pr` is set, #56364)*
14. `release_pool` — WorkspacePoolManager (always, in `finally`)

Two bounded self-correction loops (`max_debug_iterations = 3`, ≤ 4 attempts):

- **Loop A** wraps steps 2–4 (validate / lint failures → DebugEngineer → regen).
- **Loop B** wraps steps 9–10 (build failure or Observer DQ verdict ≠ pass →
  DebugEngineer → retry).

`resolve_dependencies`, `verify_table_built`, `reconcile`, `open_pr` escalate
immediately on failure (no retry).

## Auth

- **ADO REST + git push:** AAD bearer token, resource
  `499b84ac-1321-427f-aa17-267ca6975798`. Get via:
  ```bash
  TOKEN=$(az account get-access-token --resource 499b84ac-1321-427f-aa17-267ca6975798 --query accessToken -o tsv)
  git -c http.extraHeader="Authorization: Bearer $TOKEN" push
  ```
  PAT is supported as a fallback but not required.
- **Fabric SQL endpoint:** AAD token, resource `https://database.windows.net/.default`.
- **Always `git fetch origin main` before pushing** — never force-push.

## Real-Fabric verification is required

Mock-only pytest is not enough for changes that affect Fabric side effects —
routing, uploads, SQL emission, semantic-model queries. A "live" script that
uploads bytes to a OneLake path and `GET`s the same URL back is a tautology —
it proves the DFS API works, not that the agent's output is correct or that
any Fabric-side processing actually consumes the file. True end-to-end means
driving the real `EndToEndTableWorkflow` (via `dp-agents process-ticket
--from-yaml --skip-pr` for verification) and `SELECT`ing against the
resulting table to confirm rows + schema match the mapping spec.

See `scripts/verify_silver_routing_live.py` (routing smoke test) and
`scripts/verify_workflow_e2e_meridian.py` / `scripts/verify_silver_data_meridian.py`
(real-data harnesses) for examples. Keep these out of CI — they need live
credentials and would be flaky.

## Verification mode (`--from-yaml` + `--skip-pr`)

For verification runs and table rebuilds, drive the workflow without the
LLM YAML pipeline and without opening a PR:

```bash
dp-agents process-ticket <ticket-id> \
  --table <name> --layer silver \
  --from-yaml <path/to/existing.yaml> \
  --skip-pr \
  --repo-path <data-platform-repo>
```

What it skips: MappingParser, ConfigGenerator, PipelineValidator, expression
lint, ADOIntegrator.

What it preserves: `_seed_yaml_config_from_file` (validates the YAML's
`name` and `layer` match the args, requires `extensions.source_system` for
silver), `resolve_dependencies`, `lease_pool`, `route_yaml`, `upload_yaml`,
`run_{layer}`, `observe_{layer}`, `verify_table_built`, `release_pool`.

CLI validates the from-yaml path is under `--repo-path` so a stray file
can't be routed to write outside the engagement repo. The workflow then
validates the YAML's shape so a mismatched name/layer/missing
source_system fails before any workspace work happens — not after.

## Layer overrides

`.env` carries the gold defaults. `.env.silver` / `.env.gold` / `.env.bronze`
hold layer-specific `FABRIC_WORKSPACE_ID`, `FABRIC_LAKEHOUSE_ID`, and
`FABRIC_SQL_ENDPOINT_*` so switching layers is a single `source` command:

```bash
set -a; source .env; source .env.silver; set +a
dp-agents process-ticket <ticket> --table <name> --layer silver \
  --from-yaml <yaml> --skip-pr --repo-path <repo>
```

Engagement-specific silver `source_system` values (Meridian: `crm`,
`custodian`, `market`, `reference`, `targets`) live in `.env.silver` via
`SILVER_ALLOWED_SOURCE_SYSTEMS` — **not** in the framework's
`config/settings.yaml`, which stays BM-shaped by default.

## Silver routing (#56292)

Source-of-truth for silver `source_system` rules:

- `ALLOWED_SOURCE_SYSTEMS` resolved by
  `src/data_platform_agents/build/tools/silver_routing.py`:
  `SILVER_ALLOWED_SOURCE_SYSTEMS` env > `silver.allowed_source_systems` in
  `config/settings.yaml` > BM default (`{salesforce, sharepoint, adls,
  mapping, transform}`).
- The directory under `datalake/inputs/silver/` is the **routing key** (table
  kind). `extensions.source_system` in the YAML can name the upstream lineage
  source and may diverge for `transform/` tables — intentional; see the
  divergence test in `tests/test_silver_routing.py`.
- Silver mapping-doc template: `docs/mapping_templates/silver.md`.

## YAML-derived DQ tests (`build/tools/yaml_tests.py`)

Tests are derived from the generated YAML and embedded in the PR description.
Check kinds:

| Kind | What it does | Pass / fail / vacuous |
|---|---|---|
| `nonzero_count` | row-count, sentinel-presence | n > 0 = pass |
| `zero_rows` | not-null, domain, grain-unique, FK-orphan | violations == 0 on sampled > 0 = pass; sampled == 0 = ⚠ vacuous |
| `sentinel_rate` | per-FK sentinel-fallthrough rate | rate < 50% = pass (threshold hardcoded; #56310 to make configurable) |

### Conventions the compiler understands

- **Composite-grain facts:** `extensions.stage_plugin: check_duplicates` +
  `natural_keys: [col, col]` on a stage. Wins over the single-NK fallback.
- **Single-NK dims:** a column with `natural: true`.
- **FK expression shapes (both supported):**
  - BM canonical: `expression: "COALESCE(d_alias.dim_pk, 'SENTINEL')"`
  - Agent canonical: `expression: "d_alias.dim_pk"` with `default: "SENTINEL"`
    on the column.
- **Schema routing from alias:** `d_*` → `dimension`, `f_*` → `fact`.
- **`${defaults.*}` placeholders are skipped** — they would otherwise leak
  into domain checks as literal allowed-values or into FK extraction as fake
  sentinels.

### What's NOT yet covered (open tickets)

- BM's `check_unresolved_fks` stage-plugin sentinel shape — #56308
- Real-data inject-then-assert harness (warehouse blocks `CREATE TABLE`) — #56309
- Configurable sentinel-rate threshold — #56310
- Incremental-load row-count delta — #56311
- Silver-shape YAMLs (multi-source joins, watermark, partition-replace) — silver
  epic #56291
- Post-build hard-fail blocks PR auto-merge + diagnostic comment — **#56329 MVP**
- LLM-driven diagnosis of failures — #56334
- Bounded auto-retry on safe failure classes — #56335
- Observer `log.deltagen_dq_nulls` missing on Meridian — #56366

## Working conventions

- **Worktrees for parallel work.** Always do new work in a fresh worktree off
  `origin/main` so other branches aren't disturbed:
  ```bash
  git worktree add -b feature/<name> ../fabric-data-platform-agents-<name> origin/main
  ```
- **PR descriptions must list known gaps.** The reviewer needs to know what's
  NOT covered. ADO description limit is 4000 chars — keep it tight.
- **Verify against real data before claiming success.** Mocked unit tests prove
  the interpretation logic; only real-data runs prove the SQL semantics. See
  the verification harness pattern in PR #26409 (used `dotenv` + the existing
  `execute_sql_query` tool driving the live SQL endpoint).
- **Self-review before merge.** Re-read your own diff with a critical eye —
  ask "what real YAML shape have I not tested? what placeholder substitution
  could break the compiler? what failure mode would slip through?"
- **Code-enforced invariants, not prompt-only.** Routing rules, allowed-value
  sets, and structural guards live in code (`build/tools/silver_routing.py`,
  `discovery/guards.py`) and are unit-tested. Prompt instructions are a
  secondary defence — never the only one.
- **Silver epic (#56291) decomposition:** source-aligned vs transform vs
  bespoke. Routing/template (#56292) is the prereq; build hello-world via
  #56293 next.

## Pre-existing test failures

These tests fail on `origin/main` and are NOT regressions from current work:

- `tests/test_new_agents.py::TestExecutor::test_run_succeeds_emits_load_id`
- `tests/test_new_agents.py::TestExecutor::test_missing_orchestrator_notebook_fails`
- `tests/test_new_agents.py::TestExecutor::test_run_failed_status_is_propagated`

(The former `TestReconciler::test_no_spec_anywhere_fails_with_helpful_message`
baseline failure is FIXED as of #58368 — the Reconciler now fails loudly when no
spec exists instead of reporting a silent pass.)

A green run for your branch should match this baseline (3 failures), not zero.

## Useful files

- Workflow: `src/data_platform_agents/build/workflows/end_to_end_table.py`
- Silver routing: `src/data_platform_agents/build/tools/silver_routing.py`
- DQ tests: `src/data_platform_agents/build/tools/yaml_tests.py`
- ADO + PR mechanics: `src/data_platform_agents/build/agents/ado_integrator.py`
  (LLM tools + `_open_pr_deterministic` for commit / tests / PR)
- Fabric SQL + REST: `src/data_platform_agents/build/tools/fabric_tools.py`
- Env config: `.env` + `.env.{bronze,silver,gold}` at repo root
  (`FABRIC_WORKSPACE_ID`, `FABRIC_LAKEHOUSE_ID`, `FABRIC_SQL_ENDPOINT_SERVER`,
  `FABRIC_SQL_ENDPOINT_DATABASE`, `AZURE_DEVOPS_ORG`, `AZURE_DEVOPS_PROJECT`,
  `SILVER_ALLOWED_SOURCE_SYSTEMS`)

## Reference repos

`/Users/mbrovira/Documents/repos/`:

- `delta-gen/` — canonical Delta-Gen v2 engine (example-org/delta-gen)
- `delta-gen-template/` — codegen template (vendors a delta-gen snapshot)
- `bm_fabric_data_platform/` — production reference (authoritative for
  architecture decisions; rich source of real YAML shapes the compiler will
  eventually need to handle)
- `fabric-data-platform-demos/` — sector demos (asset-management/Meridian) —
  this is where the agent commits PRs to today

## Known production-style data bug

`fact.f_aum_snapshot.FK_ProductID` is 100% `NO_PRODUCT` on the demo data
(silver→product join broken). Filed as #56307. The PR #26409 sentinel-rate
check catches this on rebuild.
