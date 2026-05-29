# CLAUDE.md — Agent repo conventions

Repo-specific guidance for Claude (and humans) working in
`fabric-data-platform-agents`. Pair this with the project-level memories under
`~/.claude/projects/.../memory/`.

## Real-Fabric verification is required

Mock-only pytest is not enough for changes that affect Fabric side effects —
routing, uploads, SQL emission, semantic-model queries. Mirror the rule from
`feedback_real_data_verification.md`:

- Add a one-shot script under `scripts/` (driven by `dotenv` + the existing
  `FabricClient` / `execute_sql_query` tools) that exercises the change on
  the live workspace (`FABRIC_WORKSPACE_ID` / `FABRIC_LAKEHOUSE_ID` from
  `.env`).
- Run **multiple data scenarios**, including the negative path. For routing
  work that means every allowed `source_system` plus a disallowed one;
  for SQL work it means a representative built table plus the empty/all-NULL
  edge.
- Quote the live results (row counts, sentinel rates, file paths in
  OneLake) in the PR description. Never claim verified on pytest output
  alone.
- Keep these scripts out of CI — they need live credentials and would be
  flaky. Manual invocation only.

### A round-trip is not end-to-end

A "live" script that uploads bytes to a OneLake path and `GET`s the same
URL back is a tautology — it proves the DFS API works, not that the agent's
output is correct or that any Fabric-side processing actually consumes the
file. `scripts/verify_silver_routing_live.py` is a **routing/upload smoke
test**, not end-to-end verification. It uses hand-crafted YAML strings and
never invokes the LLM agents, the silver/gold orchestrator notebooks, or
the SQL endpoint.

True end-to-end verification for the build agents means: drive the real
`EndToEndTableWorkflow` (via `dp-agents process-ticket`), let the LLM
produce the YAML, let the silver/gold-template notebook run, then `SELECT`
against the resulting table to confirm rows + schema match the mapping
spec. Anything less is a smoke test — label it as such in the PR.

## Architecture authority

`bm_fabric_data_platform/` is the canonical reference (see
`reference_repos`). When in doubt about layout, naming, or YAML shape, the
agent's behaviour should match BM, not invent a new pattern. New conventions
that diverge from BM need explicit user sign-off and a note in the relevant
mapping template (`docs/mapping_templates/`).

## Code-enforced invariants, not prompt-only

Routing rules, allowed-value sets, and structural guards live in code
(`tools/silver_routing.py`, `discovery/guards.py`) and are unit-tested.
Prompt instructions are a secondary defence — never the only one. If you
catch yourself adding a rule to a system prompt, ask whether it belongs as a
deterministic check first.

## Pre-existing test failures

On `origin/main` (as of c81bfeb), these tests fail and are NOT regressions
from current work:

- `tests/test_new_agents.py::TestExecutor::test_run_succeeds_emits_load_id`
- `tests/test_new_agents.py::TestExecutor::test_missing_orchestrator_notebook_fails`
- `tests/test_new_agents.py::TestExecutor::test_run_failed_status_is_propagated`
- `tests/test_new_agents.py::TestReconciler::test_no_spec_anywhere_fails_with_helpful_message`

A green run for your branch should match this baseline, not zero failures.

## Silver routing (#56292)

Source-of-truth for silver `source_system` rules:

- `ALLOWED_SOURCE_SYSTEMS` in `src/data_platform_agents/tools/silver_routing.py`
  — extend here AND add a BM real-data check before introducing a new value.
- The directory under `datalake/inputs/silver/` is the **routing key**
  (table kind). `extensions.source_system` in the YAML can name the
  upstream lineage source and may diverge for `transform/` tables — this is
  intentional; see the divergence test in `tests/test_silver_routing.py`.

## Push / commit etiquette

- Pull from ADO before pushing (`feedback_no_force_push`). The user
  typically pushes themselves via the Fabric portal for Fabric items in
  `platform/`; pure code changes can go via normal `git push`.
- Don't commit `scripts/demo_*.py` or anything that doesn't belong to your
  branch's scope — stage files by name, not `git add -A`.

## Parallel sessions

Multiple Claude sessions may be running in this repo on different feature
branches. Before broad refactors, check `git branch -a` for `+` markers
(branches checked out in other worktrees) and confirm scope orthogonality
before touching shared files like `tools/file_tools.py`.
