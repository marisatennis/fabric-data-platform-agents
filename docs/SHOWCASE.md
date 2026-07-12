# Autonomous Data-Platform Agent — what it does

A multi-agent system that takes an **Azure DevOps ticket** describing a new
data-platform table and drives it, autonomously, all the way to a **reviewable
pull request backed by a real, tested table in Microsoft Fabric**.

## The proof: one ticket → one built table → one tested PR

**Ticket #55858** — "Implement `d_account` (gold dimension)" — was handed to the
agent. With no human in the loop it:

1. **Parsed** the mapping markdown into a structured spec
2. **Generated** a delta-gen YAML config (including a multi-branch `CASE`
   calculated column and a string→boolean cast)
3. **Validated** it — the validator caught a bad first attempt, the debug agent
   fixed it, and a deterministic linter confirmed every expression resolves
   against the real source schema
4. **Built the table** in Fabric by invoking the per-table notebook
5. **Verified** the table actually exists and has rows (not just "the notebook
   exited 0")
6. **Ran data-quality tests** derived from the YAML, against the live table
7. **Opened a PR** with the config + the test results embedded as evidence

**Result — PR #26367**, `dimension.d_account`:

| Check | Value | Status |
|---|---|---|
| Row count > 0 | 22 | ✅ |
| AccountID / AccountNaturalID / Name not null | 0 | ✅ |
| Segment domain ⊆ {Key, Strategic, Core, Unknown} | 0 violations | ✅ |
| Market domain ⊆ {Wholesale, Retail} | 0 violations | ✅ |
| AccountStatus / LastModifiedDate / IsKeyAccount not null | 0 | ✅ |

The generated logic actually works in the data:
- `AccountTier` (CASE): Platinum 7, Gold 7, Silver 8
- `IsKeyAccount` (string→bool CASE): True 7, False 15
- Zero null keys, all domain values valid.

## How it's built

A **deterministic workflow** orchestrates a set of specialised agents — LLM-powered
where judgement is needed, plain code where it isn't:

```
ADO ticket
  │
  ▼
MappingParser → ConfigGenerator → PipelineValidator → [deterministic lint]
  → FabricUploader → Executor (builds the table) → verify-table gate
  → Observer → Reconciler → ADOIntegrator (opens the PR with test evidence)
```

- **Provider-agnostic**: runs on Anthropic *or* Azure OpenAI (gpt-5.x), selectable
  per client.
- **Guard rails**: token/wall-clock budget, stall detection, human-in-the-loop gate.
- **Trustworthy by construction**: success is proven by deterministic gates
  (the table exists, has rows, passes YAML-derived DQ checks) — not by an LLM's
  self-report or a notebook exit code.

See `docs/ADR-001-agentic-architecture.md` for the design rationale.

## What made it hard (and what we learned)

Getting to a *trustworthy* green run surfaced a series of subtle failure modes,
each fixed:

- A notebook-status poll that hit the wrong URL and reported false 30-minute
  timeouts — the notebook had actually finished in 4 minutes.
- A "false success": the orchestrator ran but never built the target table,
  because an empty file-scope was stringified to `"[]"` and matched nothing.
- A validator that *paraphrased* a broken expression into working SQL and so
  passed it — fixed with a deterministic linter that checks the literal config
  against the real source schema.
- SQL-endpoint metadata lag making fresh-table tests transiently fail — fixed by
  waiting for the endpoint to sync before testing.
- A YAML-derived test suite that ran green but **didn't actually verify the
  things that matter on a fact** — no FK referential integrity, no composite-
  grain dedupe, "0 violations" reported as pass even on an empty column.
  Closed in PR #26409: FK orphan + sentinel-rate + grain-unique generators,
  and a non-vacuous-pass guard that distinguishes "0 on populated" from "0 on
  empty". The new sentinel-rate check immediately surfaced a 100%-broken
  product join on the demo's `f_aum_snapshot` (#56307) — the test suite
  doing exactly what it should.

The throughline: **an autonomous agent is only as good as its ability to prove
its own work is correct.** Most of the engineering went into the checks, not the
generation.

## Status

The end-to-end chain works on a real ticket today (dim + fact end-to-end). Remaining
work is tracked across a small number of ADO epics:

- **Silver-layer support** (epic #56291) — source-aligned, transform, bespoke;
  routing prereq #56292, source-aligned hello-world #56293 next.
- **Complexity coverage** (#55949) — multi-path facts, full-feature dim/fact,
  bespoke ETL detect-and-escalate.
- **Production hardening** (#55956) — workspace-pool concurrency, cost tracking,
  re-run safety, security.
- **Test framework hardening** — post-build hard-fail blocks PR auto-merge
  (#56329 MVP), LLM-driven diagnosis (#56334), bounded auto-retry on safe
  classes (#56335), configurable sentinel threshold (#56310), incremental
  delta check (#56311), BM `check_unresolved_fks` plugin (#56308), Spark-
  notebook real-data mutation harness (#56309).
