# `synthetics/` — SUITE: generate synthetic engagement fixtures

Turns a **scenario brief** into a complete, self-consistent engagement
fixture — discovery inputs, source data with planted DQ issues, and the
golden reference — so the discovery → modelling → build pipeline can be
exercised and **evaluated** on engagements that don't exist yet. The
hand-built worked example this generalises is the
Kingsway retail engagement fixture; this suite is the machine that makes the
next twenty.

```
brief (wizard / YAML)      ScenarioSpec               fixture on disk
─────────────────────▶  ──────────────────▶  ┌── source-data/   CSVs, planted+verified DQ
 ask → propose →         ONE ground truth:   ├── discovery-inputs/  .vtt/.eml/intake,
 revise → confirm        cast, systems,      │        quotes embedded VERBATIM
                         tables, metrics,    ├── expected/  golden catalogue + ADRs
                         planted DQ sigs,    │        (schema-valid, timestamps resolved
                         decisions,          │         from the real generated files)
                         contradictions,     └── checker gate — fixture will not
                         QUOTE BANK               emit unless it agrees with itself
```

## Use it

```bash
# interactive: multi-round Q&A, revise any section, accept → brief.yaml
dp-agents synth brief --out briefs/acme.yaml

# generate + verify (deterministic given brief + seed; LLM-free)
dp-agents synth generate --brief briefs/acme.yaml --out examples/engagements/acme
```

Both commands need no credentials, no LLM and no Fabric.

## Design invariants (the lessons from building Kingsway by hand)

1. **One ground truth.** Every artefact derives from the `ScenarioSpec`;
   nothing is written twice. The spec snapshot ships with the fixture
   (`scenario-spec.yaml`) so the eval harness can read the planted
   signatures programmatically.
2. **Quote bank, verbatim.** The spec pre-writes every citable sentence;
   the narrative writer embeds them exactly; the artefact emitter cites
   *only* quote-bank entries with timestamps **resolved by re-parsing the
   generated .vtt through the discovery normalizer**. Citation integrity is
   by construction — then still checked.
3. **Planted issues are signed.** Each DQ pick plants deterministically and
   records an exact signature (which keys, how many rows, which entity-day)
   that the checker asserts against the emitted CSVs. Never "probably
   present" — the Kingsway build lost a planted issue to an unlucky RNG
   stream twice; the menu makes that impossible.
4. **The gate is the contract.** `checker.check_fixture` (schemas +
   citations + planted data + cross-links) must return zero problems or
   the generation fails. Template and future LLM implementations of the
   designer/narrative stages are interchangeable *because* the gate doesn't
   care who produced the files.

## Module map

| module | role |
|---|---|
| `schemas.py` | `ScenarioBrief` (human input) and `ScenarioSpec` (ground truth) |
| `wizard.py` | interactive brief elicitation: ask → propose → revise → confirm |
| `designer.py` | template designer: brief → spec (LLM designer is a future drop-in) |
| `dq_menu.py` | 7 planted-issue kinds, each `plant()` + `verify()` + signature |
| `datagen.py` | deterministic CSV engine (reference / event-stream / snapshot / movement shapes, .99 price points, weekday + till-hour shapes) |
| `narrative.py` | template transcript/email/intake writers + the verbatim-quote post-check |
| `artefacts.py` | golden catalogue + ADR emitter (validates against discovery schemas before writing) |
| `checker.py` | the gate — generalisation of the Kingsway fixture's consistency check |
| `workflow.py` | orchestration with the bounded repair loop |

## Scope + follow-ups

- Deterministic template narrative is intentionally plainer than a human
  transcript; an **LLM narrative writer** (same verbatim post-check, same
  repair loop) is the drop-in quality upgrade. Same for an **LLM designer**
  that invents richer casts/quotes from a one-paragraph prompt.
- Event-line prices are drawn independently of the item master (visible to
  a price-reconciliation profiler, invisible to discovery/DQ testing).
- Product archetypes: `event_stream` and `periodic_snapshot`. Accumulating
  snapshots and factless facts are follow-ups.
- Generated fixtures feed `dp-eval catalog` (golden-eval harness, #55693):
  each new brief = one more eval case.
