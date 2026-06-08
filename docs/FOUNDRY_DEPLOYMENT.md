# Foundry Coordinator — Deployment Guide

This guide explains how to deploy the Phase-3 Foundry coordinator + the ADO webhook receiver. The Phase-1 tools and Phase-2 agents run locally; this is the production entry point that replaces the local CLI for routine new-table tickets.

## Architecture

```
   ADO work-item event
          │
          ▼
┌─────────────────────────┐
│  FastAPI webhook        │  uvicorn data_platform_agents.build.foundry.webhook:app
│  /ado-webhook           │  (Container App / Functions / VM)
└────────────┬────────────┘
             │ dispatch_ticket()
             ▼
┌─────────────────────────┐
│  Foundry coordinator    │  Azure AI Foundry — top-level agent
│  (gpt-4o / gpt-4o-mini) │  Picks `run_end_to_end_workflow` tool
└────────────┬────────────┘
             │ tool call
             ▼
┌─────────────────────────┐
│  EndToEndTableWorkflow  │  Local Python (Anthropic sub-agents)
│  parse → … → PR         │
└─────────────────────────┘
```

## Required Azure resources

1. **Azure AI Foundry project** with a deployed chat model (e.g. `gpt-4o`).
   Note the project endpoint URL and the deployment name.
2. **Workspace pool** (`agent-pool-1`, …) in Fabric, with one bronze/silver/gold/log/reporting workspace each.
3. **Control table** `log.agent_pool_state` populated with one row per pool (status='available'). See [Bootstrap SQL](#bootstrap-sql) below.
4. **Service principal** with:
   - Foundry: Cognitive Services User on the AI project
   - Fabric: Member role on every workspace in every agent pool
   - ADO: Project Collection Build Service (for repo + pipeline access)
   - Key Vault: Secrets User (for the Anthropic key + ADO PAT)
5. **App registration / webhook secret**: pre-shared secret the ADO webhook will send in the `Authorization: Basic` header.

## Environment variables

```bash
# Foundry
AZURE_AI_PROJECT_ENDPOINT="https://<project>.cognitiveservices.azure.com"
AZURE_AI_MODEL_DEPLOYMENT="gpt-4o"
FOUNDRY_AGENT_NAME="data-platform-coordinator"          # optional

# Anthropic — used by the sub-agents
ANTHROPIC_API_KEY="<from Key Vault>"

# Fabric SQL endpoint — used by Observer + Reconciler + WorkspacePoolManager
FABRIC_SQL_ENDPOINT_SERVER="<guid>.datawarehouse.fabric.microsoft.com"
FABRIC_SQL_ENDPOINT_DATABASE="log"

# ADO
AZURE_DEVOPS_ORG_URL="https://dev.azure.com/<org>"
AZURE_DEVOPS_PROJECT="<project>"
AZURE_DEVOPS_PAT="<from Key Vault>"
ADO_WEBHOOK_SECRET="<pre-shared secret>"

# Data-platform repo
REPO_PATH="/repos/data-platform"
```

## Install and run

```bash
# Install with the Foundry extras
pip install -e ".[foundry]"

# Local smoke test
uvicorn data_platform_agents.build.foundry.webhook:app --host 0.0.0.0 --port 8080

# Health check
curl http://localhost:8080/healthz
```

## Configure the ADO service hook

In Azure DevOps **Project settings → Service hooks → + Create subscription**:

| Setting | Value |
|---|---|
| Service | Web Hooks |
| Trigger | Work item created / Work item updated |
| Area path filter | (optional, narrow to your scope) |
| Tag filter | `agent` |
| URL | `https://<your-host>/ado-webhook` |
| HTTP headers | `Authorization: Basic <ADO_WEBHOOK_SECRET>` |
| Resource details to send | All |

Tickets tagged `agent` will now fire the webhook on every state change. The coordinator decides whether to launch the workflow.

## Bootstrap SQL

Run once against the `log` lakehouse SQL endpoint:

```sql
-- Pool state table consumed by WorkspacePoolManager
CREATE SCHEMA IF NOT EXISTS log;

CREATE TABLE IF NOT EXISTS log.agent_pool_state (
    pool_id           NVARCHAR(64)  NOT NULL PRIMARY KEY,
    status            NVARCHAR(16)  NOT NULL DEFAULT 'available',
    leased_by_ticket  NVARCHAR(64)  NULL,
    leased_at         DATETIME2     NULL,
    released_at       DATETIME2     NULL,
    bronze_ws_id      NVARCHAR(64)  NOT NULL,
    silver_ws_id      NVARCHAR(64)  NOT NULL,
    gold_ws_id        NVARCHAR(64)  NOT NULL,
    log_ws_id         NVARCHAR(64)  NOT NULL,
    reporting_ws_id   NVARCHAR(64)  NOT NULL
);

-- Reconciliation specs control table (optional fallback source)
CREATE TABLE IF NOT EXISTS control.reconciliation_specs (
    table_name  NVARCHAR(128) NOT NULL PRIMARY KEY,
    spec_yaml   NVARCHAR(MAX) NOT NULL,
    updated_at  DATETIME2     NOT NULL DEFAULT SYSUTCDATETIME()
);

-- One row per provisioned pool. Replace GUIDs with the real workspace IDs.
INSERT INTO log.agent_pool_state
  (pool_id, status, bronze_ws_id, silver_ws_id, gold_ws_id, log_ws_id, reporting_ws_id)
VALUES
  ('pool-1', 'available', '<bronze-ws-1>', '<silver-ws-1>', '<gold-ws-1>', '<log-ws-1>', '<reporting-ws-1>'),
  ('pool-2', 'available', '<bronze-ws-2>', '<silver-ws-2>', '<gold-ws-2>', '<log-ws-2>', '<reporting-ws-2>');
```

## Deployment targets

Same options as the rest of the platform:

| Target | When to use |
|---|---|
| **Azure Container Apps** | Recommended. Always-on, scale-to-zero, easy KEDA scaling on webhook rate |
| **Azure Functions (HTTP trigger)** | If you already have a Functions footprint and want pay-per-call |
| **Container on a VM** | Dev / first-cut only |

Container image:
```dockerfile
FROM python:3.11-slim
RUN apt-get update && apt-get install -y unixodbc unixodbc-dev curl gnupg \
    && curl https://packages.microsoft.com/keys/microsoft.asc | apt-key add - \
    && curl https://packages.microsoft.com/config/debian/12/prod.list > /etc/apt/sources.list.d/msprod.list \
    && apt-get update && ACCEPT_EULA=Y apt-get install -y msodbcsql18 \
    && rm -rf /var/lib/apt/lists/*
COPY . /app
WORKDIR /app
RUN pip install -e ".[foundry]"
EXPOSE 8080
CMD ["uvicorn", "data_platform_agents.build.foundry.webhook:app", "--host", "0.0.0.0", "--port", "8080"]
```

## Observability

- Structured logs flow to stdout (structlog). Pipe to Container Apps logging or Application Insights.
- Every workflow run writes to `log.deltagen_run_metrics` (sub-agent runs) and emits a thread in Foundry (coordinator run). Both are searchable.
- For per-ticket trace: filter logs by `workflow_id` (emitted as a field on every step log line) and cross-reference with the Foundry thread URL the coordinator returns.

## Shadow mode (recommended for first 2 weeks)

Set `DP_AGENTS_SHADOW_MODE=1` (TODO: wire into ADOIntegrator) to make the agent open the PR but skip the auto-complete flag. PRs sit waiting for human review — gives you a chance to spot bad runs before they merge.
