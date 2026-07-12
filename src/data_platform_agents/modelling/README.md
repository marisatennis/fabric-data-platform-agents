# Modelling & mapping suite (the missing middle)

**Stage 2 of the pipeline** (`discovery → modelling → build`): turns an approved
`requirements-catalog.yaml` (the discovery output) into the **source-to-target
mapping files** the build suite's `MappingParser` consumes. This is the bridge that
was previously done by hand between discovery and build.

**Status: implemented.** Umbrella **#56410**.

## Agents (`modelling/agents/`)

| Agent | Ticket | Role |
|---|---|---|
| `SourceProfiler` | #56411 | Read + profile the real source schemas (read-only); ground the catalogue's source (§3) and data-quality (§4) sections |
| `Modeller` | #56412 | Approved requirements → entities, relationships, conformed dimensions/facts, keys, SCD intent (conceptual + logical model) |
| `SourceToTargetMapper` | #56413 | Logical model + source schemas → gold mapping files (→ build) |

The agents chain **SourceProfiler → Modeller → SourceToTargetMapper**, passing the
profile report → logical model → mapping files through `AgentResult.artifacts`
(see `tests/modelling/test_pipeline.py`).

## Design notes

- **Read-only source connectivity** via the `SourceConnector` protocol
  (`profiling/connectors.py`): `SqliteSourceConnector` for synthetic sources
  (tests) and `FabricSourceConnector` for real Fabric schemas + data (wraps the
  build suite's `LakehouseQuery` SQL endpoint). No write path exists.
- **Profiling is deterministic** (`profiling/profiler.py`) — null rates,
  cardinality, candidate keys, PII, referential gaps are code, not model output.
- **The logical model** (`schemas/logical_model.py`) mirrors the `logical_model:`
  block the real Meridian catalog carries (`examples/engagements/meridian/`).
- **Testing needs no live Fabric / `az login`** — sources are mocked with
  synthetic in-memory SQLite shaped like the real Meridian systems. See the repo
  `CLAUDE.md` "Modelling suite" section.

## Known gaps / follow-ups

- Profiling-derived data-quality findings embed evidence in the finding text; a
  typed `ProfilingCitation` in the `SourceCitation` union would make it a
  first-class citation.
- The mapper emits gold dim/fact mappings; bronze-ingest and silver-conform
  mapping generation from silver entities is a natural extension.
- Source-system slug resolution (silver `source_system` routing key) is
  best-effort from the silver-entity name until the catalog carries it explicitly.
- `FabricSourceConnector` is unit-tested with a fake SQL client; live validation
  against a real workspace needs `az login`.
