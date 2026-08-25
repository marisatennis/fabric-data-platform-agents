"""Deterministic capability gate for generated delta-gen YAML (B3 / D7, #58378).

The LLM ``ConfigGenerator`` can emit a YAML that *looks* valid and even passes
an LLM dry-run, yet names a stage plugin the engine never registers. At runtime
``PlanBuilder._invoke_stage_plugin`` answers an unknown plugin with a warning
and returns the DataFrame untouched (Kingsway D7) — a data-corrupting silent
no-op. This gate resolves every ``extensions.stage_plugin`` /
``extensions.transform`` and the write policy against the engine capability
manifest and turns a mismatch into a typed, catchable
:class:`~...core.capabilities.CapabilityMismatchError`.

Deterministic and dialect-independent — it parses the YAML and consults the
manifest; it runs no Spark and makes no Fabric calls, so ``PipelineValidator``
can run it *before* the LLM validation loop and reject a bad config before Loop
A burns a debug/regeneration attempt on it.
"""

from __future__ import annotations

import yaml

from ...core.capabilities import (
    CapabilityMismatchError,
    EngineCapabilities,
    load_capabilities,
)


def check_yaml_capabilities(
    yaml_config: str, caps: EngineCapabilities | None = None
) -> list[CapabilityMismatchError]:
    """Return every capability mismatch in ``yaml_config`` (empty = clean).

    Checks, in the order the engine would hit them:

    * each stage's ``extensions.stage_plugin`` is a registered stage plugin;
    * each column's ``extensions.transform`` is a registered column plugin;
    * ``policies.optimisation.load_mode`` is an accepted load mode;
    * ``policies.optimisation.merge_strategy`` is accepted (merge mode only).

    Collects all problems rather than raising on the first, so a run report can
    show the full picture. ``${defaults.*}`` placeholders are skipped — they are
    resolved by the engine's macro expansion, not a literal plugin name.
    """
    caps = caps or load_capabilities()
    try:
        doc = yaml.safe_load(yaml_config) or {}
    except yaml.YAMLError:
        # A YAML parse error is the LLM validator's job, not ours — don't
        # double-report it as a capability problem.
        return []
    if not isinstance(doc, dict):
        return []

    problems: list[CapabilityMismatchError] = []

    def _is_placeholder(value: object) -> bool:
        return isinstance(value, str) and value.strip().startswith("${")

    for stage in doc.get("stages") or []:
        if not isinstance(stage, dict):
            continue
        stage_name = stage.get("name")
        ext = stage.get("extensions") or {}
        plugin = ext.get("stage_plugin")
        if plugin and not _is_placeholder(plugin):
            try:
                caps.check_stage_plugin(str(plugin), stage=stage_name)
            except CapabilityMismatchError as exc:
                problems.append(exc)

        for col in stage.get("columns") or []:
            if not isinstance(col, dict):
                continue
            col_ext = col.get("extensions") or {}
            transform = col_ext.get("transform")
            if transform and not _is_placeholder(transform):
                try:
                    caps.check_column_plugin(str(transform), column=col.get("name"))
                except CapabilityMismatchError as exc:
                    problems.append(exc)

    optimisation = ((doc.get("policies") or {}).get("optimisation")) or {}
    load_mode = optimisation.get("load_mode")
    if load_mode and not _is_placeholder(load_mode):
        try:
            caps.check_load_mode(str(load_mode))
        except CapabilityMismatchError as exc:
            problems.append(exc)
        # merge_strategy only matters when the writer actually merges.
        if str(load_mode) == "merge":
            strategy = optimisation.get("merge_strategy")
            if strategy and not _is_placeholder(strategy):
                try:
                    caps.check_merge_strategy(str(strategy))
                except CapabilityMismatchError as exc:
                    problems.append(exc)

    return problems


def assert_yaml_capabilities(
    yaml_config: str, caps: EngineCapabilities | None = None
) -> None:
    """Raise the first :class:`CapabilityMismatchError` in ``yaml_config``."""
    problems = check_yaml_capabilities(yaml_config, caps)
    if problems:
        raise problems[0]
