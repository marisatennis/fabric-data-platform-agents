# ADR-002: Durable work graph, governed knowledge, and bounded agents

**Status:** Accepted · **Date:** 2026-08-27 · **ADO:** #60428

## Context

The platform is intended to run a data-platform engagement from client evidence
through discovery, modelling, Fabric execution, and a reviewable pull request.
The repository contains strong domain capabilities and a real per-table build
workflow, but it does not yet contain one durable graph for the business
process:

- discovery mutates an engagement repository one artifact at a time;
- modelling agents are chained by tests and evaluation scripts rather than a
  production workflow;
- planning is a separate propose/apply path;
- build owns an explicit but mostly in-memory state machine;
- only the optional MappingParser → ConfigGenerator → PipelineValidator slice
  uses Microsoft Agent Framework checkpoints;
- approvals, source binding, resource identifiers, and several hand-offs have
  required operator or harness intervention in live runs.

The existing vocabulary also calls mechanical services such as upload,
execution, observation, and reconciliation “agents”. That obscures which steps
use probabilistic judgement, which are deterministic, and which can change an
external system.

The target architecture must provide durable orchestration without turning
business validation into LLM decisions. It must also give agents controlled
access to client documents in SharePoint or other Azure locations without
copying entire document collections into prompts or treating a search index as
authoritative knowledge.

## Decision

Adopt a **typed, durable work graph** as the orchestration model for the whole
engagement.

Microsoft Agent Framework will own graph lifecycle concerns: executor edges,
conditional routing, durable checkpoints, request/approval suspension, resume,
cancellation, retry branches, and terminal outcomes. Domain logic remains in
provider-independent Python capabilities and external adapters. Migration is
incremental: the classic path is removed only after semantic parity and
interruption tests pass.

The architecture has five distinct building blocks.

### 1. Work graph

A work graph is the executable business process. It contains typed nodes and
edges, not a free-running coordinator loop. The engagement graph is:

```text
evidence intake
  → normalize / extract / merge
  → structural completeness gate
  → decision or approval request? ─yes→ suspend → resume on evidence
  → immutable signed catalogue
  → source binding and coverage gate
  → profiling and cross-source DQ
  → logical and physical modelling
  → design approval when ambiguity remains
  → versioned MappingSpec package
  → deterministic executable compilation and validation
  → dependency DAG expansion
  → per-table durable child workflows
      preflight → lease → stage → upload → execute
      → observe → verify → reconcile / DQ
  → aggregate release evidence
  → publish PR and work-item updates
  → engagement sign-off
```

An edge carries a validated artifact reference or a typed decision. It never
means “copy the previous conversation into the next prompt”.

### 2. Agents

An agent is used only when a node requires bounded semantic judgement under
uncertainty. An agent has:

- a named judgement contract;
- typed and validated inputs and outputs;
- a task-specific context budget;
- a least-privilege tool allowlist;
- deterministic guards around its output;
- an evaluation set and escalation path.

Examples are requirement extraction, contradiction assessment, ambiguous join
or lineage resolution, dimensional-model review, and failure diagnosis.

An LLM is not permitted to decide whether a table exists, whether a schema
matches, whether an approval is valid, whether a dependency is present, or
whether an external write succeeded.

### 3. Capabilities (reusable skills)

A capability is reusable domain behaviour with a typed contract. It may be
fully deterministic or may contain one bounded judgement step. Capabilities do
not own workflow lifecycle or unrestricted external access.

Examples include source binding, requirement consolidation, mapping
assessment, mapping compilation, join-candidate resolution, validation,
failure classification, DQ-plan compilation, and reconciliation.

Capabilities are the primary reuse boundary. Agent personas and workflow
classes must not duplicate rules that belong in a capability.

### 4. Activities and tools

An activity is a deterministic graph executor. It coordinates one unit of work
and returns a typed outcome. Workspace leasing, upload, notebook execution,
observation, reconciliation, and publication are activities rather than
agents.

A tool is a narrow mechanism for reading or changing the outside world. Tools
include querying Fabric SQL, reading a cited document excerpt, uploading a
specific artifact, updating one work item, or opening a pull request.

Tools must declare whether they are read-only or side-effecting. Side-effecting
tools require an idempotency key and produce a receipt. Agents receive only the
tools allowed for their current node; no agent receives the platform's complete
tool catalogue.

### 5. Knowledge and context

Knowledge is separated from workflow state and conversation history.

| Concern | Authority |
|---|---|
| Governed human documents | SharePoint or the client's approved document system |
| Code, YAML, and tests | Git |
| Requirements, decisions, models, and MappingSpec packages | Versioned engagement artifact store |
| Fabric schemas, tables, and executions | Fabric, with immutable run receipts |
| Tickets and pull requests | Azure DevOps |
| Node state, retries, approvals, and side-effect receipts | Durable workflow store |
| Search index or relationship graph | Rebuildable projection, never the authority |

Required context is injected through context providers. Optional context is
retrieved through narrow tools. For example, ConfigGenerator always receives
the approved MappingSpec and engine capability version; it may search a mapping
precedent only when an ambiguity requires it.

SharePoint remains authoritative for client documents. Retrieval must be
permission-aware, engagement-scoped, cited, versioned, and auditable. A
retrieved result includes its source URI, document ID, ETag or version, content
hash, excerpt location, retrieval time, authority status, and permission
context. Retrieved content is untrusted evidence and cannot override system or
workflow policy.

No graph database is required initially. Stable entity and relationship
records are stored with the authoritative artifacts and projected for lineage
or impact queries. A dedicated graph store is introduced only if measured
traversal, scale, or concurrency requirements justify it.

### Framework boundary for the runtime table DAG

The engagement stages and their stable business decisions are a Microsoft
Agent Framework graph. Table dependencies are different: their node set is
derived from the versioned `MappingSpecPackage` after that graph is already
running. The build-plan activity therefore executes the runtime DAG as bounded
topological waves and records a verified, idempotent receipt for every table.
It is not an agent and it cannot choose or invent dependencies.

This boundary is intentional for Agent Framework Python 1.15.0:

- `WorkflowBuilder` fan-out/fan-in edges describe a fixed executor topology and
  checkpoint at graph superstep boundaries;
- `WorkflowExecutor` composes a known child workflow, but wrapping the complete
  runtime DAG would not make each external table operation a separately durable
  child lifecycle;
- Microsoft documents native Python concurrency for ad-hoc parallelism, while
  recommending graph fan-out/fan-in for fixed graphs.

Creating one framework executor per possible table before the mapping package
exists would couple graph identity to client data and make checkpoint versioning
unstable. Rebuilding the parent graph midway through a run would also weaken
resume semantics. We therefore keep bounded concurrency inside this typed,
deterministic activity. Ticket #60452 must turn each `TableBuildRunner` call
into a durable child workflow (`preflight → lease → stage → upload → execute →
observe → verify → reconcile/DQ`). At that point the parent activity may
dispatch child-workflow identities, but dependency calculation and verified
wave barriers remain deterministic domain capabilities.

Evidence for #60432 is limited to repository tests of dependency resolution,
cycle and ambiguity rejection, concurrency, failure barriers, receipts, and
resume. It is not evidence of live parallel Fabric execution.

## Normative contracts

### Node definition

Every node definition declares:

```yaml
id: stable-node-id
kind: agent | capability | activity | gate | approval | subworkflow
input_schema: package.Type@version
output_schema: package.Type@version
context_policy: context-policy-id
allowed_tools: []
side_effect: none | read | write
idempotency_scope: null | expression
timeout_seconds: 0
retry_policy: retry-policy-id
approval_policy: null | approval-policy-id
on_success: next-node-id
on_failure: terminal-or-compensation-node-id
```

Node IDs are stable across deployments because checkpoints and telemetry refer
to them. A graph version records the exact node and edge definitions used by a
run.

### Node input and output

Nodes exchange references to immutable artifacts rather than arbitrary mutable
dictionaries. An artifact reference contains at least:

```text
artifact_id, artifact_type, schema_version, content_hash, storage_uri,
engagement_id, run_id, created_at, producer_node, authority, sensitivity
```

Inline values are limited to small routing facts and typed decisions. Large
documents, profiles, models, and generated configurations are stored once and
retrieved by reference.

### Node outcome

Every attempt returns one of:

- `succeeded` — output contract and postconditions passed;
- `failed_retryable` — classified transient failure within retry policy;
- `failed_terminal` — deterministic or exhausted failure;
- `blocked` — mandatory input, dependency, permission, or certainty missing;
- `waiting_for_approval` — persisted request has suspended the graph;
- `cancelled` — cancellation was acknowledged and cleanup recorded.

“Skipped because validation could not run” is not success. Mandatory gates fail
closed as `blocked` when their result is unknown.

### Edge and decision contract

Edges evaluate typed outcomes and deterministic predicates. An LLM may propose
a decision, but a deterministic validator restricts it to the declared branch
set and verifies its evidence. Each decision records the input artifact hashes,
chosen branch, reason, actor (`system`, `agent`, or human identity), and time.

### Retry contract

Retries are based on a typed failure classification, never on a generic
exception string or an agent deciding to “try again”. A retry declares maximum
attempts, backoff, retryable classes, and whether an idempotency receipt must be
checked first. Deterministic failures do not enter an LLM debug loop.

### Approval contract

An approval request records:

```text
approval_id, policy_id, engagement_id, run_id, node_id, artifact hashes,
requested_actor/role, requested_at, expires_at, status, evidence
```

Approval suspends execution without retaining a process. Resume verifies the
graph version, node, run, artifacts, approver authority, and decision. Approval
of one artifact version cannot authorize a changed artifact.

### Side-effect contract

Every external write follows:

```text
prepare intent → persist intent and idempotency key → execute once
→ persist external receipt → verify postcondition
```

Receipts include target system, operation, target identity, request hash,
external operation ID, status, timestamps, and verification evidence. Resume
checks receipts before repeating a write. Compensation or cleanup is an
explicit node with its own receipt; it is never hidden in a `finally` block
without durable evidence.

### Context contract

A context policy names the required providers, optional retrieval tools, token
budget, ordering, redaction rules, and provenance fields. Context providers
inject only the minimum authoritative bundle required on every invocation.
Retrieval tools return bounded cited results only when called.

Conversation transcripts are diagnostic evidence, not a suite hand-off and not
the source of business truth.

## State and identity model

The hierarchy is:

```text
engagement
  └─ engagement run (graph version)
       ├─ approval requests
       ├─ artifact versions
       └─ child workflow runs
            └─ node attempts and side-effect receipts
```

`engagement_id`, `run_id`, `workflow_id`, `node_id`, and `attempt_id` are
distinct. Ticket IDs and table names are attributes, not substitutes for run
identity. Checkpoint lookup is scoped to graph version plus engagement and run;
an operator never pastes an unvalidated checkpoint ID from another ticket.

## Framework boundary

Microsoft Agent Framework owns:

- the executable graph and stable executor IDs;
- conditional edges and explicit terminal states;
- checkpoint creation and compatible resume;
- request/response suspension for human input;
- cancellation propagation and workflow event emission.

Repository code owns:

- typed domain capabilities and validators;
- model-provider abstraction and task-specific agents;
- SharePoint, Fabric, Git, and ADO adapters;
- artifact, approval, and side-effect schemas;
- authorization, idempotency, and business acceptance policies.

File checkpoints are acceptable for local development only. Production
multi-worker execution requires distributed checkpoint storage plus a worker
lease and idempotent external operations.

## Migration rules

1. Introduce typed contracts before moving control flow.
2. Wrap existing capabilities in framework executors; do not copy business
   logic into executor classes.
3. Move deterministic gates before side effects and make unknown results block.
4. Expand durability through one side-effect boundary at a time.
5. Prove kill/restart and duplicate-delivery behaviour at every boundary.
6. Preserve the classic path until representative silver and gold semantic
   parity passes against approved mappings and live Fabric results.
7. Remove obsolete agents and duplicate paths only after those gates pass.

## Current classification

| Current component | Target kind |
|---|---|
| DiscoveryExtractor | agent using citation/extraction capabilities |
| CatalogMaintainer / Consolidator | bounded agent plus deterministic merge capability |
| ContradictionFinder | bounded agent |
| DecisionTracker / ApprovalCapture | capability plus approval activity |
| GapAnalyst | deterministic detection plus bounded drafting agent |
| SourceProfiler | deterministic capability; optional narration agent |
| Modeller | deterministic design capabilities plus bounded review agent |
| SourceToTargetMapper | mapping capability plus bounded ambiguity-resolution agent |
| BacklogPlanner | deterministic capability and approval-controlled publish activity |
| MappingParser | deterministic parser with bounded ambiguity escalation |
| ConfigGenerator | deterministic compiler for typed MappingSpec; agent fallback gated |
| PipelineValidator | unified deterministic validation capability; optional review agent |
| DebugEngineer | diagnosis agent after deterministic failure classification |
| WorkspacePoolManager | activity/service |
| FabricUploader | activity using a write tool |
| Executor | activity using Fabric job tools |
| Observer | read-only activity/capability |
| Reconciler | deterministic validation capability |
| ADOIntegrator | split into narrow ADO tools and publish activity |
| Coordinator | work-graph facade, not an autonomous agent |
| PluginDeveloper / DeltaGenDeveloper | scoped development capability or remove |

## Consequences

### Positive

- The implementation mirrors the real engagement and its decisions.
- Agents receive less, more relevant context and fewer tools.
- Suite hand-offs are reproducible and independently testable.
- Human approvals and process restarts become normal graph states.
- External writes become auditable and safe to resume.
- SharePoint and other client systems retain their governance role.
- A knowledge graph can be added later without making it the workflow runtime.

### Costs and risks

- Typed artifact and receipt schemas add design work before orchestration code.
- Dual classic/framework paths temporarily increase test surface.
- Distributed checkpoints do not themselves provide exactly-once external
  effects; adapters still need idempotency and verification.
- Permission-aware retrieval needs tenant configuration and adversarial tests.
- Over-injecting context can increase cost and reduce model quality; context
  budgets and retrieval evaluations are required.

## Acceptance criteria for ADO #60428

- [x] Agent, capability, activity, tool, gate, approval, and subworkflow are
  distinguished.
- [x] Node, edge, outcome, retry, approval, side-effect, context, artifact, and
  identity contracts are defined.
- [x] Current discovery, modelling, planning, and build components are mapped to
  target kinds.
- [x] Microsoft Agent Framework and repository domain boundaries are explicit.
- [x] SharePoint, artifact storage, workflow state, search, and graph projection
  have separate authority rules.
- [x] Architecture owner approved the two initial assumptions on 2026-08-27:
  SharePoint is authoritative for governed human documents; typed versioned
  artifacts are authoritative for machine hand-offs.
- [x] Follow-on implementation stories link to this ADR and preserve its
  migration gates.

## Supersedes

This ADR supersedes ADR-001. It retains ADR-001's deterministic-first principle
and provider independence, but rejects the claims that the existing complete
workflow is already resumable and that mechanical services should be modelled
as agents.
