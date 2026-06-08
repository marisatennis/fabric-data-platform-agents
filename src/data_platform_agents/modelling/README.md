# Modelling & mapping suite (the missing middle)

**Stage 2 of the pipeline** (`discovery → modelling → build`): turns an approved
`requirements-catalog.yaml` (the discovery output) into the **source-to-target
mapping files** the build suite's `MappingParser` consumes. This is the bridge that
today is done by hand between discovery and build.

**Status: ticketed, not yet implemented** — this package is a skeleton so the
missing middle has a home and a stable import path. Umbrella **#56410**.

## Planned agents (`modelling/agents/`)

| Agent | Ticket | Role |
|---|---|---|
| `SourceProfiler` | #56411 | Read + profile the real source schemas; ground the catalogue's source (§3) and data-quality (§4) sections |
| `Modeller` | #56412 | Approved requirements → entities, relationships, conformed dimensions/facts, keys (conceptual + logical model) |
| `SourceToTargetMapper` | #56413 | Logical model + source schemas → bronze/silver/gold mapping files (→ build) |

Each is currently a documented placeholder that raises `NotImplementedError` with
its ticket reference. The discovery side already emits a `logical_model` block in
`requirements-catalog.yaml` (see `examples/engagements/meridian/`) — that is the
contract this suite will produce and the build suite will consume.
