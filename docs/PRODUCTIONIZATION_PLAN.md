# Productionization Plan: End-to-End Autonomous Build Agents

**Status**: Draft for review · **Date**: 2026-05-12

## Goal

Agents that can take an ADO ticket from "new" to "merged PR" with zero human keystrokes — generating the YAMLs, uploading them to Fabric, spinning up their own dev workspace, running the pipelines, observing the results, iterating until correct, reconciling against the spec, and opening the PR with a summary back on the ticket.

## End-to-End Workflow

```
┌──────────┐  ┌───────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────────┐  ┌──────────┐  ┌─────┐
│  Ticket  │→ │  Mapping  │→ │   YAML   │→ │  Fabric  │→ │ Workspace│→ │  Execute   │→ │ Observe  │→ │ PR  │
│   (ADO)  │  │ (markdown)│  │   gen    │  │  upload  │  │   spin   │  │ orchestr.  │  │ + DQ     │  │     │
└──────────┘  └───────────┘  └──────────┘  └──────────┘  └──────────┘  └────────────┘  └──────────┘  └─────┘
                                                                              │              │
                                                                              │              ▼
                                                                              │        ┌──────────┐
                                                                              └────────│ Iterate  │
                                                                                       │ (debug)  │
                                                                                       └──────────┘
                                                                                              │
                                                                                              ▼
                                                                                       ┌──────────┐
                                                                                       │ Reconcile│
                                                                                       └──────────┘
```

Each transition is an agent or a pair of agents handing off via a shared `AgentContext`.

## Runtime Architecture (Hybrid Foundry)

Confirmed earlier: **Azure AI Foundry hosts the top-level coordinator agent and orchestration loop. Sub-agents stay as Anthropic-backed Python.**

- **Foundry coordinator**: owns thread state, audit log, retry/timeout policy, the ADO webhook entry-point, and the human-handoff escalation path. Wraps the existing Python runtime as a Foundry tool.
- **Sub-agents** (Anthropic SDK + Claude Sonnet/Haiku, current `core/runtime.py`): unchanged execution model, just invoked by Foundry instead of the local CLI.

Why hybrid: keeps the working multi-agent code we already have; gives us Foundry's managed thread state, audit trail, and ADO connectors at the top; avoids a months-long full migration.

## Per-Agent Capability Matrix

Existing agents marked with ✓; new agents with ◆; agents that need significant expansion with △.

| Agent | Current state | Workflow role | New capabilities needed |
|---|---|---|---|
| **Coordinator** ✓ | Anthropic, working | Top-level loop, agent dispatch | Move to Foundry; add escalation hooks |
| **MappingParser** ✓ | Anthropic, working | Markdown → structured spec | None — already generic |
| **ConfigGenerator** ✓ | Anthropic, working | Spec → YAML | Use new delta-gen v2 schema; produce gold + silver YAMLs |
| **Architect** ✓ | Anthropic, working | Design review | None |
| **PipelineValidator** ✓ | Anthropic, stub-ish | YAML schema validation | Move to real `deltagen.providers.YamlConfigProvider` |
| **DebugEngineer** ✓ | Anthropic, working | Error → fix | Read from Fabric Lakehouse log tables |
| **FabricUploader** ◆ | — | Push YAMLs + notebooks into Fabric workspace | **New** — needs Fabric REST client |
| **WorkspacePoolManager** ◆ | — | Lease / release from a pool of layer-workspace sets | **New** — reads/writes `log.agent_pool_state`; runs cleanup notebook on release |
| **Executor** ◆ | — | Trigger silver/gold orchestrator notebooks, poll for completion | **New** — Fabric REST `jobs/instances` API |
| **Observer** ◆ | — | Read run metrics + DQ violations from Lakehouse log tables | **New** — Lakehouse query (SQL endpoint or REST) |
| **Reconciler** ◆ | — | Compare gold output against reconciliation spec from ticket | **New** — query gold tables, run row-count/checksum/sample assertions |
| **ADOIntegrator** △ | Stubs only | Read tickets/mapping links, comment, create branch, open PR, trigger pipelines | **Expand** — full `azure-devops-python-api` integration |
| **DeltaGenDeveloper** ✓-stubbed | `raise NotImplementedError` | Build engine features/plugins on demand | Out of scope for first cut |
| **PluginDeveloper** ✓-stubbed | `raise NotImplementedError` | Build custom column/stage plugins | Out of scope for first cut |

## New Capabilities (shared tools, not agents)

These are infrastructure the agents use. They live in `src/data_platform_agents/build/tools/` (replacing the current stubs).

### 1. `tools/fabric_client.py` — Fabric REST API wrapper
- SPN auth via Key Vault (`fabric_libs.auth.keyvault`)
- Workspace CRUD: create, delete, list, get by name
- Item CRUD: upload notebooks (`.Notebook` dirs), lakehouses, semantic models
- Files upload to lakehouse `Files/` (YAMLs, libs.zip)
- Job control: `POST /jobs/instances`, poll status, fetch stdout/stderr
- Permissions: assign workspace roles to user / SPN

### 2. `tools/ado_client.py` — Azure DevOps integration (real)
- Work items: read ticket body, parse linked mapping file, comment, update state
- Repos: create branch, commit files, open PR, link PR↔ticket
- Pipelines: trigger by name (e.g., `developer-workspace-deployment`), poll status, fetch logs
- Auth: PAT (dev) or workload identity (prod)

### 3. `tools/lakehouse_query.py` — Read DQ + metrics
- SQL endpoint query helper (`pyodbc` or Fabric REST GraphQL)
- Convenience: `get_run_metrics(table_name, load_id)`, `get_dq_violations(table_name)`, `get_unresolved_fks(table_name)`
- Used by Observer and Reconciler

### 4. `tools/reconciliation.py` — Spec-driven validation
- Loads reconciliation spec from ticket attachment or `design/reconciliation/<table>.yaml`
- Supported assertions: `row_count_min`, `row_count_max`, `expected_columns`, `unique_keys`, `not_null_columns`, `sum_equals`, `sample_match`
- Returns structured `ReconciliationReport` for the agent to post back

## Workflow State Machine

The Coordinator drives the workflow as an explicit state machine — each state is one agent invocation, transitions are decided by the prior agent's output + a per-state retry/escalation policy.

```
new_ticket
  ↓
parse_mapping            (MappingParser)
  ↓
generate_yaml            (ConfigGenerator)
  ↓
validate_schema          (PipelineValidator — pure Pydantic, fast fail)
  ↓ (fail → debug_yaml)
ensure_workspace         (WorkspaceManager — create or reuse `agent-<ticket>`)
  ↓
upload_yaml              (FabricUploader)
  ↓
run_silver               (Executor — silver-orchestrator notebook)
  ↓ (fail → debug_run)
run_gold                 (Executor — gold-orchestrator notebook)
  ↓ (fail → debug_run)
observe                  (Observer — collect metrics + DQ)
  ↓
reconcile                (Reconciler — assert against spec)
  ↓ (fail → debug_data — iterate up to N times)
open_pr                  (ADOIntegrator — commit, PR, link, comment)
  ↓
done | escalate
```

State transitions, retry counts, and timeouts live in `config/workflow.yaml` so they're tweakable without code changes.

## Phasing

**Phase 1 — Foundations (1–2 weeks)**
- `tools/fabric_client.py` (auth + workspace + items + job control)
- `tools/ado_client.py` (work items + repos + pipelines)
- `tools/lakehouse_query.py` (SQL endpoint helper)
- Fix existing env/config (`AZURE_AI_ENDPOINT` mismatch, `bm-agents` vs `dp-agents` rename)

**Phase 2 — New agents on existing runtime (1–2 weeks)**
- `FabricUploader`, `WorkspaceManager`, `Executor`, `Observer`, `Reconciler` — Anthropic-backed, same pattern as current agents
- Wire into a new `EndToEndTableWorkflow` (Python orchestration, no Foundry yet)
- Test end-to-end against a real dev Fabric workspace using a known-good ticket

**Phase 3 — Foundry coordinator (1 week)**
- Build the Foundry agent that calls the Python workflow as a tool
- ADO webhook → Foundry entry-point
- Replace the local CLI as the production trigger
- Keep the CLI working for dev/debugging

**Phase 4 — Production hardening (ongoing)**
- Real-world tickets in shadow mode (agent runs but doesn't open the PR — posts a "what I would have done" comment)
- Tune state-machine policies based on failure modes
- Graduate to auto-PR with reviewer-only approval gate

## Decisions (locked in)

1. **Workspace strategy — pooled by layer**.
   Production layout has one workspace per medallion layer (bronze / silver / gold / log / reporting). For agents, we maintain a **pool of N parallel layer-sets** (`agent-pool-1`, `agent-pool-2`, …), each containing the five layer workspaces. Agents *lease* a pool on ticket pickup, run, release it. This avoids the cost of spinning up workspaces per ticket while preserving isolation between concurrent agent runs.

   - Pool size is configurable (start with 2, grow as concurrency demands).
   - Pool state lives in a control table (`log.agent_pool_state`) so the lease/release is durable across coordinator restarts.
   - On release, the agent runs a cleanup notebook that drops the test tables it created (filtered by load_id from `log.deltagen_run_metrics`).
   - `WorkspaceManager` becomes `WorkspacePoolManager` — leases/releases instead of create/delete.

2. **Reconciliation spec source — multi-source, agent decides**.
   Agent checks three sources in order:
   1. **ADO ticket attachment** (recon-spec.yaml attached to the ticket) — first because BA can override
   2. **Repo file** at `design/reconciliation/<table>.yaml` — version-controlled defaults
   3. **Control table** `control.reconciliation_specs` — runtime overrides without a code change

   Whichever source provides a spec wins; if multiple, the lower-numbered source overrides. `Reconciler` agent emits a "spec source: ticket / repo / table" line in its report so it's obvious which one was used.

3. **PR policy — auto-merge to main, human gate to test and prod**.
   Trust gradient matches the deployment pipeline:
   - Agent opens PR → CI green + recon green → **auto-merge to `main`**
   - main → test promotion: human reviews the agent's recon report and PR diff
   - test → prod promotion: human reviews end-to-end (existing process)

   Agents never touch `test` or `prod` branches directly. Auto-merge happens only on `main` after CI + recon both pass.

4. **Failure escalation — three channels**.
   When the agent gives up after N debug iterations (`N=3` default, configurable per state):
   - **ADO ticket comment**: structured "what I tried / what failed / debug trace" — always
   - **Teams / email notification** to a triage channel — for fast pickup
   - **Open a separate ADO bug** tagged `agent-failure` — for trend analysis (recurring failure patterns)

   The ticket assignee is NOT auto-changed — humans triage from the Teams channel and decide whether to reassign.

5. **Cost cap**: per-ticket token budget (default $5) tracked in `log.agent_run_costs`. Hard escalation if exceeded mid-run. *(Decision deferred to first-cut implementation; not blocking.)*

## Out of scope (for this plan)

- Plugin development by `PluginDeveloper` — defer until we have ≥1 real-world plugin request
- Delta-Gen engine work by `DeltaGenDeveloper` — handled directly by humans in the `delta-gen` repo
- Power BI / semantic model generation — gold YAMLs only; reports stay human-built
- Multi-source-system support beyond what `fabric_libs.ingestion` already covers
