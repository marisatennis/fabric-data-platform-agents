"""Build suite — turns an approved mapping/spec into a built, tested Fabric table + PR.

The third stage of the platform pipeline (discovery → modelling → build). Eight
agents (MappingParser, ConfigGenerator, PipelineValidator, DebugEngineer, Executor,
Observer, Reconciler, ADOIntegrator) plus deterministic helpers, orchestrated by
the workflows in ``build.workflows`` and the Foundry coordinator in ``build.foundry``.
"""
