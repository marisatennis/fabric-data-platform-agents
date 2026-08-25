# Build suite

**Stage 3 of the pipeline** (`discovery → modelling → build`): turns an approved
mapping/spec into a **built, tested Fabric table with a PR**, driven from an ADO
ticket. This is the original, production suite — it ships PRs today to the
sector-demo repos.

## Agents

| Agent (`build/agents/`) | Role |
|---|---|
| `MappingParser` | mapping doc (MD) → structured spec |
| `ConfigGenerator` | spec → delta-gen YAML |
| `PipelineValidator` | validates the YAML / schema |
| `DebugEngineer` | diagnoses failures, drives the self-correction loops |
| `Executor` | runs the template notebook in Fabric |
| `Observer` | reads build/DQ outcomes |
| `Reconciler` | gold reconciliation against a spec |
| `ADOIntegrator` | commit, tests, PR |
| `Architect`, `DeltaGenDeveloper`, `PluginDeveloper`, `Coordinator` | design review, engine/plugin dev, orchestration |

Plus deterministic helpers: `WorkspacePoolManager`, `FabricUploader`.

## Layout

```
build/
├── agents/      # the agents above
├── workflows/   # end_to_end_table (the 14-step), new_table, bug_fix, plugin_development
├── foundry/     # Foundry coordinator + webhook (managed-runtime surface)
└── tools/       # fabric_tools, silver_routing, yaml_tests, ado_tools, expr_lint,
                 #   lakehouse_query, reconciliation, file_tools
```

## Entry points

```bash
# build / rebuild a table (verification mode skips the LLM YAML pipeline + PR)
dp-agents process-ticket <ticket-id> --table <name> --layer <silver|gold> \
    --from-yaml <spec.yaml> --skip-pr --repo-path <data-platform-repo>
```

```python
from data_platform_agents.build.workflows import NewTableWorkflow, BugFixWorkflow
```

The 14-step `EndToEndTableWorkflow`, its two self-correction loops, the
`--from-yaml`/`--skip-pr` verification mode, silver routing, the YAML-derived DQ
test compiler, auth, and the real-Fabric verification requirement are all
documented in the repo-root [`CLAUDE.md`](../../../CLAUDE.md).
