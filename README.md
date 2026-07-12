# Data Platform Agents

A multi-agent platform that automates a Fabric/Medallion data-platform engagement
end to end — from the **first client conversation** to a **built, tested table with
a PR**. The work is organised as **three agent suites** over a shared core, mirroring
the real engagement pipeline.

**▶ Live showcase: [agents.shesmi.com](https://agents.shesmi.com)** — the operational
console this repo generates: engagement catalogues, agent runs scored against golden
references, and the platform docs, all rendered from real artefacts.

```
   DISCOVERY                MODELLING                     BUILD
 ───────────────▶        ────────────────▶            ──────────────▶
 transcripts,            approved                      mapping files
 emails,         ═══▶    requirements-     ═══▶        → built + tested  ═══▶  PR
 questionnaire           catalog.yaml                  Fabric table
 → requirements          → conceptual /                (ticket → table → PR)
   catalogue +             logical model
   decision log            → source-to-target
                            mapping files
```

Each suite consumes the previous suite's artefact. Discovery produces the
`requirements-catalog.yaml`; modelling turns it into the source-to-target mapping;
build turns the mapping into a Fabric table and opens the PR.

## The three suites

| Suite | Package | Does | Status |
|---|---|---|---|
| **Discovery** | `discovery/` | Ingests transcripts/emails/questionnaire → a citation-backed requirements catalogue + ADR decision log; surfaces contradictions & gaps | ✅ built (6 sub-agents + intake workflow + Foundry coordinator + Teams bot) |
| **Modelling** | `modelling/` | The missing middle: source profiling → conceptual/logical model → source-to-target mapping files | ✅ built (SourceProfiler → Modeller → SourceToTargetMapper); first scored runs 2026-07-12 |
| **Build** | `build/` | ADO ticket → built + tested Fabric table → PR (8 agents + the 14-step `EndToEndTableWorkflow`) | ✅ built, shipping PRs |

The shared **`core/`** holds the runtime, base agent, LLM client and guard rails —
everything provider-agnostic that all three suites build on.

## Package layout

```
src/data_platform_agents/
├── core/            # shared: runtime, base_agent, LLM backends, guards
├── discovery/       # SUITE 1 — requirements catalogue + decisions  (discovery/README.md)
│   ├── agents/        extractor, catalog maintainer, decision tracker,
│   │                  contradiction finder, approval capture, gap analyst
│   ├── workflows/     intake (normalize → extract → … → gap-analyse)
│   └── foundry/  teams/  normalizers/  schemas/  guards.py  scaffolder.py
├── modelling/       # SUITE 2 — missing middle  (modelling/README.md)
│   └── agents/        source_profiler, modeller, source_to_target_mapper
├── build/           # SUITE 3 — ticket → table → PR  (build/README.md)
│   ├── agents/        MappingParser, ConfigGenerator, PipelineValidator,
│   │                  DebugEngineer, Executor, Observer, Reconciler, ADOIntegrator, …
│   ├── workflows/     end_to_end_table (the 14-step), new_table, bug_fix, plugin_development
│   ├── foundry/       build Foundry coordinator + webhook
│   └── tools/         fabric_tools, silver_routing, yaml_tests, ado_tools, …
└── cli.py           # dp-agents entry point

examples/engagements/   # shared worked-example fixtures (Meridian)  — examples/README.md
web/                    # the operational console (live at agents.shesmi.com) — web/README.md
templates/engagement/   # the per-engagement repo template discovery scaffolds from
```

## Quick start

```bash
pip install -e .
cp .env.example .env     # set AZURE_OPENAI_* (or ANTHROPIC_*), AZURE_DEVOPS_*, FABRIC_*
```

**Build a table** (build suite):
```bash
dp-agents process-ticket <ticket-id> --table d_contact --layer gold \
    --from-yaml path/to/spec.yaml --skip-pr --repo-path <data-platform-repo>
```

Python API:
```python
from data_platform_agents.core.runtime import AgentRuntime
from data_platform_agents.build.workflows import NewTableWorkflow

runtime = AgentRuntime()
workflow = NewTableWorkflow(runtime)
result = await workflow.execute(request="Implement d_contact dimension", ...)
```

See each suite's README for its own entry points; see [CLAUDE.md](CLAUDE.md) for the
build suite's 14-step workflow, auth, and working conventions.

## Multi-provider runtime

Two LLM backends today, a reserved third:

```bash
LLM_BACKEND=azure_openai    # a deployed Foundry model (gpt-5.4, gpt-5.1, gpt-4o) — recommended
LLM_BACKEND=anthropic       # api.anthropic.com directly
LLM_BACKEND=foundry_claude  # reserved — Foundry Anthropic Marketplace
```

Sub-agents are provider-agnostic — `runtime.call_model()` is the single abstraction.
A new backend = a class under `core/backends/` registered in `get_backend()`.

- **Tracing:** `CLAUDE_TRACE_DIR=/path` → one JSONL line per LLM call.
- **Guard rails (`core/guards.py`):** opt-in via env — `BudgetTracker`
  (`AGENT_MAX_TOKENS`/`AGENT_MAX_SECONDS`), `StallDetector` (always on), `HITLGate`
  (`HITL_REQUIRE_APPROVAL=…`).

## Where it runs

| Layer | Where | You pay for |
|---|---|---|
| **Orchestration** (this code) | Local / Container Apps / Functions / Foundry | Compute |
| **Inference** (the LLM) | Azure AI Foundry / Azure OpenAI | Tokens |
| **Notebook execution** | Microsoft Fabric | Fabric capacity |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for deployment options.

## License

MIT
