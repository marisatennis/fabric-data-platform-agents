# Deployment Architecture & Compute Options

> **Suite structure:** the platform is three agent suites over a shared `core/` (`discovery → modelling → build`); see the top-level `README.md`. This document is about *where* the orchestration runs, independent of which suite.

This document explains **where the agents run**, **what compute they use**, and **how to deploy to Azure AI Foundry**.

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                                    TRIGGER LAYER                                            │
│  How workflows get started                                                                  │
├─────────────────────────────────────────────────────────────────────────────────────────────┤
│  • CLI (local)           • ADO Webhook           • API Call            • Timer/Schedule    │
│  • IDE Extension         • GitHub Action         • Teams Bot           • Event Grid        │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
                                           │
                                           ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                              ORCHESTRATION LAYER                                            │
│  Where workflow logic runs (YOUR CODE)                                                      │
├───────────────────────┬───────────────────────┬───────────────────────┬─────────────────────┤
│   OPTION A: Local     │  OPTION B: Container  │  OPTION C: Functions  │  OPTION D: Foundry  │
│   Developer machine   │  Azure Container Apps │  Azure Functions      │  AI Foundry Agents  │
│   Good for dev/test   │  Good for production  │  Event-driven         │  Fully managed      │
└───────────────────────┴───────────────────────┴───────────────────────┴─────────────────────┘
                                           │
                                           ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                                 AI INFERENCE LAYER                                          │
│  Where LLM calls happen (AZURE)                                                            │
├─────────────────────────────────────────────────────────────────────────────────────────────┤
│                        Azure AI Foundry / Azure OpenAI                                      │
│                        • GPT-4o for complex reasoning                                       │
│                        • GPT-4o-mini for parsing/validation                                 │
│                        • Runs in Azure, you pay per token                                   │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
                                           │
                                           ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                               INTEGRATION LAYER                                             │
│  External systems agents interact with                                                      │
├───────────────────────┬───────────────────────┬───────────────────────┬─────────────────────┤
│   Azure DevOps        │   Microsoft Fabric    │   Git Repositories    │   File Systems      │
│   Work Items API      │   Notebook Execution  │   GitHub/ADO Repos    │   Local or ADLS     │
│   PR Management       │   Lakehouse Queries   │   PR Creation         │   Config Files      │
└───────────────────────┴───────────────────────┴───────────────────────┴─────────────────────┘
```

---

## Key Distinction: Orchestration vs Inference

| Layer | What It Does | Where It Runs | Cost |
|-------|--------------|---------------|------|
| **Orchestration** | Your code that coordinates agents, manages workflows, calls tools | Your compute (local, Container Apps, Functions) | Compute cost |
| **Inference** | LLM reasoning (GPT-4o generating responses) | Azure AI Foundry | Pay-per-token |

**The agents are YOUR code** - they run wherever you deploy them. They make API calls to Azure AI for the "thinking" part.

---

## Deployment Options

### Option A: Local Execution (Development)

**Best for**: Development, testing, ad-hoc tasks

```
┌──────────────────────┐     HTTPS API calls     ┌──────────────────────┐
│   Your Machine       │ ─────────────────────▶  │   Azure AI Foundry   │
│   (Python runtime)   │ ◀─────────────────────  │   (GPT-4o inference) │
│                      │                         │                      │
│   dp-agents CLI      │                         │   Pay per token      │
│   Workflows run here │                         │   ~$0.01-0.03/1K     │
└──────────────────────┘                         └──────────────────────┘
         │
         │  Also calls
         ▼
┌──────────────────────┐
│   External Systems   │
│   • ADO APIs         │
│   • Fabric APIs      │
│   • File system      │
└──────────────────────┘
```

**How to run:**
```bash
# Install locally
pip install -e .

# Set environment variables
export AZURE_AI_ENDPOINT="https://your-endpoint.openai.azure.com"
export AZURE_DEVOPS_PAT="your-pat"

# Run workflows
dp-agents new-table --mapping-file path/to/mapping.MD
```

**Pros:**
- Simple setup
- Full control
- Easy debugging

**Cons:**
- Not always-on
- No automatic triggers
- Manual execution

---

### Option B: Azure Container Apps (Production)

**Best for**: Production workloads, API access, always-on service

```
┌─────────────────────────────────────────────────────────────────┐
│                     Azure Container Apps                        │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │  Container: data-platform-agents                          │  │
│  │                                                           │  │
│  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐       │  │
│  │  │ FastAPI     │  │ Workflows   │  │ Agents      │       │  │
│  │  │ /trigger    │──│ Orchestrate │──│ Execute     │───────┼──┼──▶ Azure AI
│  │  │ /status     │  │             │  │             │       │  │
│  │  └─────────────┘  └─────────────┘  └─────────────┘       │  │
│  └───────────────────────────────────────────────────────────┘  │
│                                                                 │
│  Scale: 0-10 replicas based on load                            │
│  Cost: ~$0.10/hour when running, $0 when scaled to zero        │
└─────────────────────────────────────────────────────────────────┘
```

**Deployment:**
```bash
# Build container
docker build -t data-platform-agents .

# Push to Azure Container Registry
az acr build --registry myregistry --image data-platform-agents:v1 .

# Deploy to Container Apps
az containerapp create \
  --name dp-agents \
  --resource-group my-rg \
  --image myregistry.azurecr.io/data-platform-agents:v1 \
  --env-vars AZURE_AI_ENDPOINT=xxx AZURE_DEVOPS_PAT=secretref:ado-pat \
  --min-replicas 0 \
  --max-replicas 5
```

**Pros:**
- Always available
- Auto-scaling
- API endpoints for integration

**Cons:**
- More setup
- Container management

---

### Option C: Azure Functions (Event-Driven)

**Best for**: Triggered by events (ADO webhooks, timers, queues)

```
┌─────────────────────────────────────────────────────────────────┐
│                     Azure Functions                             │
│                                                                 │
│  ┌─────────────────┐   ┌─────────────────┐   ┌───────────────┐ │
│  │ HTTP Trigger    │   │ Timer Trigger   │   │ Queue Trigger │ │
│  │ (ADO Webhook)   │   │ (Daily scan)    │   │ (Work queue)  │ │
│  └────────┬────────┘   └────────┬────────┘   └───────┬───────┘ │
│           │                     │                     │         │
│           └─────────────────────┴─────────────────────┘         │
│                                 │                               │
│                    ┌────────────▼────────────┐                  │
│                    │  Workflow Execution     │                  │
│                    │  (Same agent code)      │──────────────────┼──▶ Azure AI
│                    └─────────────────────────┘                  │
│                                                                 │
│  Consumption plan: Pay only when running (~$0.20/million exec) │
└─────────────────────────────────────────────────────────────────┘
```

**Example: ADO Webhook Trigger**
```python
# function_app.py
import azure.functions as func
from data_platform_agents.build.workflows import NewTableWorkflow
from data_platform_agents.core.runtime import AgentRuntime

app = func.FunctionApp()

@app.function_name("ProcessADOWebhook")
@app.route(route="ado-webhook", methods=["POST"])
async def process_ado_webhook(req: func.HttpRequest) -> func.HttpResponse:
    """Triggered when ADO work item is created/updated."""
    payload = req.get_json()

    # Extract work item details
    work_item_id = payload["resource"]["id"]
    work_item_type = payload["resource"]["fields"]["System.WorkItemType"]

    if work_item_type == "User Story" and "new-table" in payload["resource"]["fields"].get("System.Tags", ""):
        runtime = AgentRuntime()
        workflow = NewTableWorkflow(runtime)

        result = await workflow.execute(
            request=payload["resource"]["fields"]["System.Title"],
            ticket_id=str(work_item_id),
        )

        return func.HttpResponse(f"Workflow completed: {result.status.value}")

    return func.HttpResponse("Ignored")
```

---

### Option D: Azure AI Foundry Agents (Preview)

**Best for**: Fully managed, if you want Azure to handle orchestration

```
┌─────────────────────────────────────────────────────────────────┐
│                  Azure AI Foundry Project                       │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │                    Agents Service                        │   │
│  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐      │   │
│  │  │ Agent:      │  │ Agent:      │  │ Agent:      │      │   │
│  │  │ Coordinator │──│ ConfigGen   │──│ Validator   │      │   │
│  │  └─────────────┘  └─────────────┘  └─────────────┘      │   │
│  │                                                          │   │
│  │  Tools: Code Interpreter, File Search, Custom Functions  │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  Vector Stores (for grounding)                          │   │
│  │  • delta-gen docs                                        │   │
│  │  • mapping file conventions                              │   │
│  │  • existing YAML examples                                │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  Fully managed - you upload tools, Azure runs everything       │
└─────────────────────────────────────────────────────────────────┘
```

**Deployment via Azure AI Foundry SDK:**
```python
from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential

# Connect to your Foundry project
client = AIProjectClient(
    credential=DefaultAzureCredential(),
    endpoint="https://your-project.services.ai.azure.com",
)

# Create an agent with tools
agent = client.agents.create_agent(
    model="gpt-4o",
    name="ConfigGenerator",
    instructions="""You are the Configuration Generator for a Fabric Data Platform.
    You generate delta-gen YAML configurations from mapping specifications...""",
    tools=[
        {"type": "code_interpreter"},  # Can execute Python
        {"type": "file_search"},        # Search uploaded docs
        {
            "type": "function",         # Custom tool
            "function": {
                "name": "validate_yaml",
                "description": "Validate YAML syntax",
                "parameters": {...}
            }
        }
    ],
    tool_resources={
        "file_search": {
            "vector_store_ids": ["vs_xxx"]  # Your knowledge base
        }
    }
)

# Create a thread and run
thread = client.agents.threads.create()
message = client.agents.threads.messages.create(
    thread_id=thread.id,
    role="user",
    content="Generate YAML for d_contact dimension from this spec: ..."
)

run = client.agents.threads.runs.create(
    thread_id=thread.id,
    agent_id=agent.id
)

# Poll for completion
while run.status in ["queued", "in_progress"]:
    run = client.agents.threads.runs.retrieve(thread_id=thread.id, run_id=run.id)
    time.sleep(1)
```

---

## Recommended Architecture by Use Case

| Use Case | Recommended Option | Why |
|----------|-------------------|-----|
| **Development/Testing** | Local (Option A) | Fast iteration, easy debugging |
| **Production API** | Container Apps (Option B) | Always-on, scalable, API endpoints |
| **Event-Driven** | Functions (Option C) | Cost-effective, triggered by ADO/timers |
| **Fully Managed** | Foundry Agents (Option D) | Least code, Azure handles orchestration |
| **Hybrid** | Local + Functions | Dev locally, deploy triggers to Functions |

---

## Compute Costs Comparison

| Option | Compute Cost | AI Inference Cost | Total (est. 100 workflows/day) |
|--------|--------------|-------------------|--------------------------------|
| **Local** | $0 (your machine) | ~$2-5/day | ~$2-5/day |
| **Container Apps** | ~$3/day (always on) | ~$2-5/day | ~$5-8/day |
| **Functions** | ~$0.10/day | ~$2-5/day | ~$2-5/day |
| **Foundry Agents** | Included in AI | ~$3-7/day | ~$3-7/day |

*AI inference cost assumes ~20K tokens per workflow at GPT-4o pricing*

---

## What About Fabric Notebook Execution?

**Important**: When agents run Fabric notebooks for testing, the notebooks run **in Fabric** (not in your orchestration compute).

```
Your Orchestration                    Microsoft Fabric
┌─────────────────┐                  ┌─────────────────────────────┐
│                 │  1. API call     │                             │
│ PipelineValid-  │ ───────────────▶ │  Fabric Workspace           │
│ ator Agent      │                  │  ┌─────────────────────┐   │
│                 │  2. Poll status  │  │ Spark Notebook      │   │
│ (Runs locally   │ ◀──────────────▶ │  │ (Runs on Fabric     │   │
│  or in cloud)   │                  │  │  Spark compute)     │   │
│                 │  3. Get results  │  └─────────────────────┘   │
│                 │ ◀─────────────── │                             │
└─────────────────┘                  └─────────────────────────────┘

Notebook execution is billed to your Fabric capacity, not your orchestration compute.
```

---

## Quick Start: Deploy to Azure Functions

1. **Create Function App:**
```bash
az functionapp create \
  --name dp-agents-func \
  --resource-group my-rg \
  --consumption-plan-location westeurope \
  --runtime python \
  --runtime-version 3.11 \
  --functions-version 4 \
  --storage-account mystorageaccount
```

2. **Configure Settings:**
```bash
az functionapp config appsettings set \
  --name dp-agents-func \
  --resource-group my-rg \
  --settings \
    AZURE_AI_ENDPOINT="https://xxx.openai.azure.com" \
    AZURE_DEVOPS_ORG_URL="https://dev.azure.com/myorg" \
    FABRIC_WORKSPACE_ID="xxx"

# Store PAT in Key Vault
az keyvault secret set --vault-name myvault --name ado-pat --value "xxx"
```

3. **Deploy:**
```bash
func azure functionapp publish dp-agents-func
```

4. **Set up ADO Webhook:**
   - Go to ADO Project Settings → Service Hooks
   - Create webhook for "Work item created"
   - URL: `https://dp-agents-func.azurewebsites.net/api/ado-webhook`

---

## Summary

| Question | Answer |
|----------|--------|
| **Where do agents run?** | Your compute (local, Container Apps, Functions) or Foundry |
| **Where does AI inference run?** | Azure AI Foundry (always) |
| **What do I pay for?** | Compute (if cloud) + AI tokens |
| **Can I run locally?** | Yes, for dev/testing |
| **How do I trigger workflows?** | CLI, API, webhooks, timers, queues |
| **Where do notebooks run?** | In Fabric (billed to Fabric capacity) |
