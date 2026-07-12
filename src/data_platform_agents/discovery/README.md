# Discovery suite

**Stage 1 of the pipeline** (`discovery → modelling → build`): runs the **pre-build
discovery phase** of an engagement. It ingests meeting transcripts, emails and a
client questionnaire and maintains a **citation-backed `requirements-catalog.yaml`**,
an **ADR-style decision log**, and surfaces contradictions & gaps — to cut billable
discovery hours and produce a defensible "who decided what, and why" trail.

## Agents (`discovery/agents/`)

| Agent | Role |
|---|---|
| `extractor` | high-recall extraction of cited items from artefacts (citations enforced in code) |
| `maintainer` (`catalog_merge`) | high-precision merge into the catalogue; preserves approved, supersedes/retires |
| `decision_tracker` (`decision_lifecycle`) | ADR drafting + lifecycle state machine |
| `contradiction_finder` | surfaces genuine contradictions as open questions (never auto-resolves) |
| `approval_capture` | email/meeting/Teams evidence → finalises ADR approvals |
| `gap_analyst` | drafts next-meeting agenda + follow-up emails, chases TBD owners |

## Layout

```
discovery/
├── agents/        the agents above (+ their *_models.py)
├── workflows/     intake — normalize → extract → contradiction-find →
│                  catalog-maintain → decision-track → gap-analyse
├── foundry/       Foundry coordinator (multi-tenant tools, model-swap)
├── teams/         Bot Service surface (chat + adaptive-card approvals)
├── normalizers/   transcript (.vtt) / email / questionnaire normalizers
├── references/    artefact reference + citation resolution
├── repo/          engagement repo I/O
├── schemas/       catalogue / decision / approval schemas
├── guards.py      code-enforced invariants (no requirement without a citation, …)
└── scaffolder.py  scaffolds a per-engagement repo from templates/engagement/
```

## Outputs

The catalogue and decision records (see `examples/engagements/meridian/` for a
worked example) are the contract the **modelling** suite consumes. The
`requirements-catalog.yaml` is also rendered as a navigable site by
`web/catalog-explorer/` (see `web/README.md`).

Invariants live in `guards.py` (code, not prompts): no requirement without a source
citation; no decision `approved` without approval evidence; no silent contradiction
resolution; no catalogue write without recording prompt version + input hashes.
