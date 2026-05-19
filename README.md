# Data Platform Agents

A **generic multi-agent framework** for automating Fabric/Medallion data platform tasks. Use it across multiple projects - not tied to any specific implementation.

## What It Does

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│  INPUT                           AGENTS                         OUTPUT          │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│  Mapping File (MD)  ──▶  MappingParser ──▶ ConfigGenerator ──▶  YAML Config    │
│                                    │              │                             │
│  ADO Ticket         ──▶  Coordinator ────────────┤                             │
│                              │                   │                             │
│  Error Message      ──▶  DebugEngineer ──────────┤                             │
│                              │                   │                             │
│  Feature Request    ──▶  DeltaGenDeveloper ──────┼──▶  Code Changes           │
│                              │                   │                             │
│                          Architect ◀─────────────┤                             │
│                          (Reviews)               │                             │
│                                                  ▼                             │
│                                          PipelineValidator ──▶  Test Results  │
│                                                  │                             │
│                                                  ▼                             │
│                                          ADOIntegrator ──▶  Ticket Updates    │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

## Agents

| Agent | What It Does |
|-------|--------------|
| **Coordinator** | Orchestrates workflows, delegates to specialists |
| **Architect** | Reviews designs, validates patterns, suggests improvements |
| **MappingParser** | Parses markdown mapping specs into structured data |
| **ConfigGenerator** | Generates delta-gen YAML configurations |
| **DeltaGenDeveloper** | Develops delta-gen features (core, plugins, schema) |
| **PluginDeveloper** | Creates custom plugins and tests |
| **DebugEngineer** | Analyzes errors, traces root causes, suggests fixes |
| **PipelineValidator** | Validates configs, runs tests in Fabric |
| **ADOIntegrator** | Creates/updates ADO tickets, links PRs |

## Where It Runs

| Component | Where | You Pay For |
|-----------|-------|-------------|
| **Orchestration** (your code) | Local / Container Apps / Functions | Compute |
| **AI Inference** (GPT-4o) | Azure AI Foundry | Tokens |
| **Notebook Execution** | Microsoft Fabric | Fabric capacity |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for detailed deployment options.

## Quick Start

### 1. Install
```bash
pip install -e .
```

### 2. Configure
```bash
cp .env.example .env
# Edit with your values:
#   AZURE_AI_ENDPOINT=https://your-endpoint.openai.azure.com
#   AZURE_DEVOPS_PAT=your-pat
#   FABRIC_WORKSPACE_ID=your-workspace-id
```

### 3. Run
```bash
# Implement a new table
dp-agents new-table \
    --mapping-file design/mapping/gold/dimension/D_Contact.MD \
    --output datalake/inputs/gold/dimension/d_contact.yaml

# Fix a pipeline bug
dp-agents fix-bug \
    --error "Column 'contact_email' not found" \
    --yaml-path datalake/inputs/gold/dimension/d_contact.yaml

# Create a plugin
dp-agents create-plugin \
    --name dedupe_composite \
    --type stage

# Interactive mode
dp-agents interactive
```

## Using in Your Project

This is a **generic framework**. To use it with your specific data platform:

### 1. Configure Paths
Edit `config/settings.yaml`:
```yaml
paths:
  mapping_files: "your-project/design/mapping"
  yaml_configs: "your-project/datalake/inputs"
  plugins: "your-project/libs/plugins"
```

### 2. Add Knowledge (Optional)
Copy your project's documentation to `knowledge/` for better agent grounding:
- YAML schema reference
- Mapping file conventions
- Plugin examples
- Coding standards

### 3. Customize Agents (Optional)
Extend agents with project-specific logic:
```python
from data_platform_agents.agents import ConfigGenerator

class MyConfigGenerator(ConfigGenerator):
    @property
    def system_prompt(self) -> str:
        base = super().system_prompt
        return base + "\n\n## My Project Standards\n..."
```

## Python API

```python
import asyncio
from data_platform_agents.core.runtime import AgentRuntime
from data_platform_agents.workflows import NewTableWorkflow

async def main():
    runtime = AgentRuntime()
    workflow = NewTableWorkflow(runtime)

    result = await workflow.execute(
        request="Implement d_contact dimension",
        mapping_file="design/mapping/gold/dimension/D_Contact.MD",
        output_path="datalake/inputs/gold/dimension/d_contact.yaml",
    )

    if result.success:
        print(f"Generated: {result.artifacts['output_path']}")
    else:
        print(f"Failed: {result.error}")

asyncio.run(main())
```

## Project Structure

```
fabric-data-platform-agents/
├── config/settings.yaml          # Configuration
├── docs/ARCHITECTURE.md          # Deployment guide
├── knowledge/                    # Grounding documents
├── src/data_platform_agents/
│   ├── agents/                   # Agent implementations
│   │   ├── coordinator.py
│   │   ├── architect.py
│   │   ├── mapping_parser.py
│   │   ├── config_generator.py
│   │   ├── deltagen_developer.py  # Core delta-gen development
│   │   ├── plugin_developer.py
│   │   ├── debug_engineer.py
│   │   ├── pipeline_validator.py
│   │   └── ado_integrator.py
│   ├── core/                     # Infrastructure
│   │   ├── base_agent.py
│   │   ├── runtime.py
│   │   └── tools.py
│   ├── tools/                    # External integrations
│   │   ├── ado_tools.py          # Azure DevOps
│   │   ├── fabric_tools.py       # Microsoft Fabric
│   │   └── file_tools.py
│   ├── workflows/                # Multi-agent orchestration
│   │   ├── new_table.py
│   │   ├── bug_fix.py
│   │   └── plugin_development.py
│   └── cli.py
└── tests/
```

## Workflows

| Workflow | Steps |
|----------|-------|
| **NewTableWorkflow** | Parse Mapping → [Architect Review] → Generate YAML → Validate → [Fix] → Update ADO |
| **BugFixWorkflow** | Analyze Error → Identify Root Cause → Generate Fix → Validate → Update ADO |
| **PluginDevelopmentWorkflow** | [Architect Review] → Develop Plugin → Write Tests → Validate → Update ADO |

## Deployment Options

| Option | Best For | Compute Cost |
|--------|----------|--------------|
| **Local** | Development | Free (your machine) |
| **Container Apps** | Production API | ~$3/day (always-on) |
| **Azure Functions** | Event-driven | ~$0.10/day (pay per call) |
| **AI Foundry Agents** | Fully managed | Included in AI costs |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for setup instructions.

## Extending

### Add a New Agent
```python
from data_platform_agents.core import BaseAgent, AgentContext, AgentResult

class MyAgent(BaseAgent):
    name = "MyAgent"

    @property
    def system_prompt(self) -> str:
        return "You are..."

    def _setup_tools(self) -> None:
        self.register_tool(my_tool)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        ...
```

### Add a New Tool
```python
from data_platform_agents.core.tools import tool

@tool(name="my_tool", description="Does something")
async def my_tool(param: str) -> dict:
    return {"result": "..."}
```

## License

MIT

---

## Multi-provider runtime (added 2026-05-15)

The runtime supports two LLM backends today and a reserved third for the future:

```bash
LLM_BACKEND=azure_openai   # use a deployed Foundry model (e.g. gpt-5.4, gpt-5.1, gpt-4o)
LLM_BACKEND=anthropic      # use api.anthropic.com directly
LLM_BACKEND=foundry_claude # reserved — for when Foundry Anthropic Marketplace lands
```

Required env vars per backend:

**`azure_openai`** (recommended — uses Foundry, no personal API key):
```bash
AZURE_OPENAI_ENDPOINT=https://<your-foundry-account>.openai.azure.com/
AZURE_OPENAI_API_KEY=<from your AIServices account>
AZURE_OPENAI_DEPLOYMENT=gpt-5.4         # or gpt-5.1, gpt-4o, etc.
AZURE_OPENAI_API_VERSION=2024-12-01-preview
```

**`anthropic`**:
```bash
ANTHROPIC_API_KEY=sk-ant-…
ANTHROPIC_DEFAULT_MODEL=claude-sonnet-4-20250514   # optional
```

Sub-agents are provider-agnostic — `runtime.call_model()` is the single abstraction
point. Adding a new backend = drop a new class under `core/backends/` and register it
in `get_backend()`.

## Conversation tracing

Set `CLAUDE_TRACE_DIR=/path/to/dir` to get one JSONL line per LLM call:

```jsonl
{"ts": …, "provider": "azure_openai", "model": "gpt-5.4", "agent": "…",
 "messages": […], "response": {…}, "usage": {…}}
```

Tail it live with `tail -f $CLAUDE_TRACE_DIR/trace-*.jsonl | jq`.

## Guard rails (`core/guards.py`)

Three opt-in safety nets — all off by default unless env vars are set:

| Guard | Env var | Purpose |
|---|---|---|
| `BudgetTracker` | `AGENT_MAX_TOKENS` (2,000,000), `AGENT_MAX_SECONDS` (1,800) | Abort workflow if cumulative token or wall-clock budget exceeded |
| `StallDetector` | (always on, window=3) | Abort if two iterations propose structurally identical artefacts |
| `HITLGate` | `HITL_REQUIRE_APPROVAL=ADOIntegrator,Executor` | Pause for operator approval before listed agents (TTY only — production HITL uses Foundry threads) |

