# ADR-001: Agentic architecture — workflow-orchestrated, provider-agnostic

**Status:** Superseded by ADR-002 · **Date:** 2026-05-20

> ADR-002 preserves this decision's central principle—deterministic control
> flow with LLMs only for genuinely uncertain work—but replaces the bespoke,
> agent-centric runtime boundary with a typed, durable work graph. In
> particular, deterministic executors, uploaders, observers and publishers are
> activities or tools, not agents.

## Context

We need an agent platform that drives a data-platform ticket (a mapping doc)
through to a reviewable PR: parse → generate config → validate → run the
Fabric orchestrator → observe → reconcile → open PR. The question raised:
*is this the modern agentic architecture, or does it need to change?*

## Decision

Keep the current pattern. It matches current best practice (Anthropic's
"building effective agents" guidance and the broader industry consensus):
**deterministic workflows that call LLMs only for the genuinely fuzzy steps**,
rather than one monolithic autonomous agent in a free-running loop.

Concretely:

- **Deterministic state machine** (`EndToEndTableWorkflow`) owns control flow —
  predictable, debuggable, resumable, with explicit transitions and bounded
  retries.
- **LLM-powered agents only where reasoning is needed**: MappingParser,
  ConfigGenerator, PipelineValidator, DebugEngineer.
- **Deterministic agents where the work is mechanical**: Executor, Observer,
  Reconciler, FabricUploader, WorkspacePoolManager — no tokens, no
  hallucination surface.
- **Tools** for all side effects (SQL endpoint, Fabric REST/OneLake, ADO).
- **Guard rails**: token + wall-clock budget, stall detector, HITL gate.
- **Provider-agnostic backend**: Anthropic *or* Azure OpenAI, selected per
  client. Avoids lock-in to one vendor's hosted agent runtime — important for a
  consulting product that must run on whatever the client has.

## What this is NOT

We deliberately do **not** register the sub-agents as Foundry/hosted agents.
Foundry is used only as a **model host** (the `gpt-5.4` deployment). The
agentic behaviour is our own orchestration. A dormant `FoundryCoordinator`
exists to optionally register one top-level coordinator agent for a
webhook-driven deployment, but that is a deployment concern, not the core
design.

## Modernization levers (enhancements, not corrections)

In priority order — none require re-architecting:

1. **MCP for tools** — expose Fabric/ADO tools via Model Context Protocol for
   standardization and cross-client reuse. The only genuine "modern vs not"
   lever; currently tools are bespoke Python functions.
2. **Model routing by complexity** — cheap model for mechanical reasoning,
   frontier model for hard logic; tie to the complexity-tiering triage.
3. **Eval / test harness** — the real maturity gap. The YAML-derived test
   compiler (#55664) is the first step: derive DQ checks from the YAML, run
   them against the built table, and attach results to the PR as evidence.
4. **Deploy as a service** — run the coordinator hosted instead of local.

## Consequences

- The framework is portable and inspectable; new workflows compose from the
  same agents + guards.
- Correctness is enforced by deterministic gates (e.g. post-run
  table-exists/row-count check) and YAML-derived tests, not by trusting an
  LLM's self-report or a notebook exit code.
- Complexity tiering (mechanical vs standard vs complex tickets) will route to
  different budgets/gates/HITL on top of this same backbone.
