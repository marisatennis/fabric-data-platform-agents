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

## The 13-step workflow (current main)

`src/data_platform_agents/workflows/end_to_end_table.py::execute()`.

1. `parse_mapping` — MappingParser (LLM)
2. `generate_yaml` — ConfigGenerator (LLM)
3. `validate_schema` — PipelineValidator (LLM)
4. `lint_expressions` — `ExprLint` (deterministic gate)
5. `resolve_dependencies` — `FabricClient` (deterministic gate, gold→gold;
   gold→silver + silver→silver are follow-ups under epic #56291)
6. `lease_pool` — WorkspacePoolManager
7. `upload_yaml` — FabricUploader
8. `run_{layer}` — Executor (template notebook, polled)
9. `observe_{layer}` — Observer
10. `verify_table_built` — `FabricClient` (deterministic gate)
11. `reconcile` — Reconciler (gold only, if spec exists)
12. `open_pr` — ADOIntegrator (commit + tests + auto-complete)
13. `release_pool` — WorkspacePoolManager (always, in `finally`)

Two bounded self-correction loops (`max_debug_iterations = 3`, ≤ 4 attempts):

- **Loop A** wraps steps 2–4 (validate / lint failures → DebugEngineer → regen).
- **Loop B** wraps steps 8–9 (build failure or Observer DQ verdict ≠ pass →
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

## YAML-derived DQ tests (`tools/yaml_tests.py`)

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
- **Silver epic (#56291) decomposition:** source-aligned vs transform vs
  bespoke. Routing/template (#56292) is the prereq; build hello-world via
  #56293 next.

## Useful files

- Workflow: `src/data_platform_agents/workflows/end_to_end_table.py`
- DQ tests: `src/data_platform_agents/tools/yaml_tests.py`
- ADO + PR mechanics: `src/data_platform_agents/agents/ado_integrator.py`
  (LLM tools + `_open_pr_deterministic` for commit / tests / PR)
- Fabric SQL + REST: `src/data_platform_agents/tools/fabric_tools.py`
- Env config: `.env` at repo root
  (`FABRIC_WORKSPACE_ID`, `FABRIC_LAKEHOUSE_ID`, `FABRIC_SQL_ENDPOINT_SERVER`,
  `FABRIC_SQL_ENDPOINT_DATABASE`, `AZURE_DEVOPS_ORG`, `AZURE_DEVOPS_PROJECT`)

## Reference repos

`/Users/mbrovira/Documents/repos/`:

- `delta-gen/` — canonical Delta-Gen v2 engine (KPMG-UK/delta-gen)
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
