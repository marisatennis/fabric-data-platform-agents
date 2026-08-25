"""Modelling & mapping suite — the bridge between discovery and build (#56410).

The second stage of the platform pipeline (discovery → **modelling** → build):
turns an approved ``requirements-catalog.yaml`` into the source-to-target mapping
files the build suite consumes.

- source discovery & schema profiling (#56411) — :mod:`.agents.source_profiler`
  + :mod:`.profiling` (read-only SQLite/Fabric connectors, deterministic profiler)
- conceptual & logical modeller (#56412) — :mod:`.agents.modeller` + :mod:`.logical`
- source-to-target mapper (#56413) — :mod:`.agents.mapper` + :mod:`.mapping`

The agents chain SourceProfiler → Modeller → SourceToTargetMapper, passing the
profile report, logical model, and mapping files through ``AgentResult.artifacts``.
Source systems are profiled read-only via the ``SourceConnector`` protocol —
``SqliteSourceConnector`` (synthetic, tests) or ``FabricSourceConnector`` (real
Fabric schemas + data).
"""
