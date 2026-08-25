"""Engine capability manifest — loader, typed API, and the mismatch invariant.

WHAT / WHY
----------
The modelling agents design a transformation pipeline; the Delta-Gen engine
executes it. Nothing today checks that a *designed* construct is one the engine
can actually *run*. The Kingsway trial found two ways that gap corrupts data:

* B3 — the Mapper emits ``scd_history`` stages; the engine registers no such
  stage plugin.
* D7 — ``PlanBuilder._invoke_stage_plugin`` answers an unknown plugin with
  ``logger.warning(...); return df``: it silently passes rows through. Three
  planted duplicate SKUs reached gold and a fact fanned out to 754 rows against
  645 expected while every stage reported success.

This module reads the machine-readable manifest at
``core/engine_capabilities/deltagen.yaml`` — seeded from what the engine's
``@register_stage`` / ``@register_column`` decorators actually register, not
from its docs — and exposes a typed API for asking "can the engine run this?".

A mismatch is a **typed, catchable error** (:class:`CapabilityMismatchError`),
never a warning. That is the deliberate lesson of D7: the failure that
corrupted data *was* a warning. This module is stylistically a sibling of
``core/guards.py``'s ``StageStarvedError`` (#58346) — an invariant enforced in
code, carrying enough structure that a run report can show *what* mismatched
and *what to use instead*, not just that something did.

This module is the agents-repo side of finding E3. Explicitly NOT here: the
engine-side conformance suite, and the vendoring-drift guard that proves the
platforms' vendored engine snapshots match the manifest's ``engine.commit``.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

#: Manifest-document schema versions this loader understands. The manifest is a
#: contract between two repos; refusing an unknown version is how we avoid
#: silently misreading a document whose shape has moved on.
SUPPORTED_MANIFEST_VERSIONS: frozenset[int] = frozenset({1})

#: How a designer stage kind is realised by the engine.
Realisation = Literal["native", "stage_plugin", "writer_policy", "unsupported"]

#: Category of a mismatched construct — the axis the manifest declares it on.
MismatchCategory = Literal[
    "stage_plugin",
    "column_plugin",
    "stage_kind",
    "load_mode",
    "merge_strategy",
    "stage_mode",
    "incremental_filter_mode",
]


# =============================================================================
# The typed error
# =============================================================================


class CapabilityMismatchError(RuntimeError):
    """A design references an engine capability the manifest does not declare.

    Carries the offending construct, the axis it was checked on, and — when the
    manifest knows a substitute — what to use instead, so a run report can show
    a named, actionable failure rather than a mystery no-op. Raised (never
    warned) because the incident that motivates this class, Kingsway D7, was a
    data-corrupting failure whose only signal *was* a warning nobody read.
    """

    def __init__(
        self,
        construct: str,
        category: MismatchCategory,
        *,
        stage: str | None = None,
        use_instead: str | None = None,
        incident: str | None = None,
        detail: str | None = None,
        allowed: list[str] | None = None,
    ) -> None:
        self.construct = construct
        self.category = category
        self.stage = stage
        self.use_instead = use_instead
        self.incident = incident
        self.detail = detail
        self.allowed = allowed

        where = f" [stage: {stage}]" if stage else ""
        incident_tag = f" (Kingsway {incident})" if incident else ""
        # The silent-skip explanation is only true of the two plugin axes; the
        # policy axes fail loudly at engine config-load instead.
        if category in ("stage_plugin", "column_plugin"):
            consequence = (
                "the engine has no such plugin registered — PlanBuilder would "
                "log a warning and pass the DataFrame through unchanged"
            )
        else:
            consequence = "the engine does not accept this value and would reject the config"

        fix = ""
        if use_instead:
            fix = f" Use `{use_instead}` instead."
        elif allowed:
            fix = f" Allowed: {', '.join(sorted(allowed))}."
        detail_sfx = f" {detail}" if detail else ""

        super().__init__(
            f"`{construct}` is not a supported delta-gen {category}"
            f"{incident_tag}{where}: {consequence}.{fix}{detail_sfx}"
        )


# =============================================================================
# Typed manifest structures
# =============================================================================


class PluginSpec(BaseModel):
    """A registered stage or column plugin."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str
    pack: str
    evidence: str
    summary: str = ""
    required_extensions: list[str] = Field(default_factory=list)
    optional_extensions: list[str] = Field(default_factory=list)


class StageKindRealisation(BaseModel):
    """How one designer stage *kind* is realised by the engine."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    kind: str
    via: Realisation
    plugin: str | None = None
    policy: dict[str, str] | None = None
    detail: str = ""
    evidence: str | None = None

    @property
    def supported(self) -> bool:
        return self.via != "unsupported"

    def render_tag(self) -> str:
        """A short parenthetical for the mapping doc's Stage Chain.

        Makes the realisation contract visible in the emitted doc: a reader (or
        the ConfigGenerator) sees that ``dedupe`` means the ``dedupe_keep_last``
        plugin and that ``scd_history`` is a *write policy*, not a stage plugin —
        so nobody emits ``extensions.stage_plugin: scd_history`` and hits D7.
        """
        if self.via == "native":
            return "engine-native"
        if self.via == "stage_plugin":
            return f"stage_plugin → `{self.plugin}`"
        if self.via == "writer_policy":
            pol = ", ".join(f"{k}={v}" for k, v in sorted((self.policy or {}).items()))
            return f"writer policy: {pol}"
        return "⚠ UNSUPPORTED"


class UnregisteredSpec(BaseModel):
    """A name that appears in engine docs but is NOT in the registry."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str
    kind: str  # "stage_plugin" | "column_plugin"
    use_instead: str | None = None
    incident: str | None = None
    detail: str = ""


class EngineInfo(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str
    distribution: str | None = None
    ref: str | None = None
    commit: str | None = None
    source_root: str | None = None
    verified_at: str | None = None


# =============================================================================
# The capability view
# =============================================================================


class EngineCapabilities(BaseModel):
    """A validated, queryable view of one engine's capability manifest.

    Build via :func:`load_capabilities`. All lookups are pack-aware: a plugin is
    only "registered" if its pack is in the active set (see ``packs`` on
    :func:`load_capabilities`), so a restricted runtime that never loads the
    fabric pack gets honest answers rather than false positives.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    manifest_version: int
    engine: EngineInfo
    active_packs: frozenset[str]

    stage_plugins: dict[str, PluginSpec]
    column_plugins: dict[str, PluginSpec]
    stage_kind_map: dict[str, StageKindRealisation]
    unregistered: dict[str, UnregisteredSpec]

    load_modes: frozenset[str]
    merge_strategies: frozenset[str]
    stage_modes: frozenset[str]
    incremental_filter_modes: frozenset[str]
    defaults_macros: dict[str, frozenset[str]]

    # ---- plugin queries --------------------------------------------------- #

    def registered_stage_plugins(self) -> frozenset[str]:
        return frozenset(
            n for n, p in self.stage_plugins.items() if p.pack in self.active_packs
        )

    def registered_column_plugins(self) -> frozenset[str]:
        return frozenset(
            n for n, p in self.column_plugins.items() if p.pack in self.active_packs
        )

    def is_stage_plugin_registered(self, name: str) -> bool:
        p = self.stage_plugins.get(name)
        return p is not None and p.pack in self.active_packs

    def is_column_plugin_registered(self, name: str) -> bool:
        p = self.column_plugins.get(name)
        return p is not None and p.pack in self.active_packs

    def unregistered_hint(self, name: str) -> UnregisteredSpec | None:
        """The known-impostor record for ``name``, if it is a documented no-op."""
        return self.unregistered.get(name)

    # ---- stage-kind queries ---------------------------------------------- #

    def stage_kind(self, kind: str) -> StageKindRealisation | None:
        return self.stage_kind_map.get(kind)

    def supported_stage_kinds(self) -> frozenset[str]:
        return frozenset(k for k, r in self.stage_kind_map.items() if r.supported)

    def declared_stage_kinds(self) -> frozenset[str]:
        return frozenset(self.stage_kind_map)

    def is_stage_kind_supported(self, kind: str) -> bool:
        r = self.stage_kind_map.get(kind)
        return r is not None and r.supported

    # ---- policy queries --------------------------------------------------- #

    def defaults_macros_for(self, layer: str) -> frozenset[str]:
        return self.defaults_macros.get(layer, frozenset())

    # ---- assertions (raise the typed error) ------------------------------- #

    def check_stage_kind(
        self, kind: str, *, stage: str | None = None
    ) -> StageKindRealisation:
        """Return the realisation for ``kind``, or raise if it can't be run.

        A kind the manifest does not declare at all is treated as unsupported —
        the manifest is the closed world, so an undeclared kind is a design the
        engine has never been shown to run.
        """
        realisation = self.stage_kind_map.get(kind)
        if realisation is None:
            raise CapabilityMismatchError(
                kind, "stage_kind", stage=stage,
                allowed=sorted(self.supported_stage_kinds()),
                detail="Stage kind is not declared in the engine capability manifest.",
            )
        if not realisation.supported:
            raise CapabilityMismatchError(
                kind, "stage_kind", stage=stage,
                allowed=sorted(self.supported_stage_kinds()),
                detail=realisation.detail or None,
            )
        # A stage kind realised by a plugin is only truly runnable if that
        # plugin's pack is active — catch a fabric-pack plugin on a core-only runtime.
        if realisation.via == "stage_plugin" and realisation.plugin:
            self.check_stage_plugin(realisation.plugin, stage=stage)
        return realisation

    def check_stage_plugin(self, name: str, *, stage: str | None = None) -> None:
        """Raise :class:`CapabilityMismatchError` if ``name`` is not registered.

        Enriches the error from ``known_unregistered`` when ``name`` is a known
        impostor (``dedupe_latest`` → ``dedupe_keep_last``, D7), so the message
        names the substitute and the incident rather than just "not found".
        """
        if self.is_stage_plugin_registered(name):
            return
        hint = self.unregistered.get(name)
        raise CapabilityMismatchError(
            name, "stage_plugin", stage=stage,
            use_instead=hint.use_instead if hint else None,
            incident=hint.incident if hint else None,
            detail=(hint.detail if hint else None),
            allowed=sorted(self.registered_stage_plugins()),
        )

    def check_column_plugin(self, name: str, *, column: str | None = None) -> None:
        if self.is_column_plugin_registered(name):
            return
        hint = self.unregistered.get(name)
        raise CapabilityMismatchError(
            name, "column_plugin", stage=column,
            use_instead=hint.use_instead if hint else None,
            incident=hint.incident if hint else None,
            detail=(hint.detail if hint else None),
            allowed=sorted(self.registered_column_plugins()),
        )

    def check_load_mode(self, mode: str) -> None:
        if mode not in self.load_modes:
            raise CapabilityMismatchError(
                mode, "load_mode", allowed=sorted(self.load_modes)
            )

    def check_merge_strategy(self, strategy: str) -> None:
        if strategy not in self.merge_strategies:
            raise CapabilityMismatchError(
                strategy, "merge_strategy", allowed=sorted(self.merge_strategies)
            )


# =============================================================================
# Loading
# =============================================================================


def default_manifest_path() -> Path:
    """Path to the bundled Delta-Gen manifest."""
    return Path(__file__).parent / "engine_capabilities" / "deltagen.yaml"


def _plugin_map(raw: list[dict] | None) -> dict[str, PluginSpec]:
    out: dict[str, PluginSpec] = {}
    for entry in raw or []:
        spec = PluginSpec(**entry)
        out[spec.name] = spec
    return out


def _stage_kind_map(raw: dict | None) -> dict[str, StageKindRealisation]:
    out: dict[str, StageKindRealisation] = {}
    for kind, body in (raw or {}).items():
        out[kind] = StageKindRealisation(kind=kind, **(body or {}))
    return out


def _unregistered_map(raw: list[dict] | None) -> dict[str, UnregisteredSpec]:
    out: dict[str, UnregisteredSpec] = {}
    for entry in raw or []:
        spec = UnregisteredSpec(**entry)
        out[spec.name] = spec
    return out


def build_capabilities(
    doc: dict, *, packs: tuple[str, ...] | None = None
) -> EngineCapabilities:
    """Build a validated :class:`EngineCapabilities` from a parsed manifest dict.

    ``packs`` restricts which plugin packs count as registered; ``None`` means
    every pack the manifest declares. Raises ``ValueError`` on an unknown
    ``manifest_version`` — a contract we don't know how to read is refused, not
    guessed at.
    """
    version = doc.get("manifest_version")
    if version not in SUPPORTED_MANIFEST_VERSIONS:
        raise ValueError(
            f"Unsupported capability manifest_version {version!r}; this build "
            f"understands {sorted(SUPPORTED_MANIFEST_VERSIONS)}. Refusing to "
            "load rather than silently misread a moved contract."
        )

    declared_packs = tuple(p["name"] for p in doc.get("packs", []) if "name" in p)
    active = frozenset(packs if packs is not None else declared_packs)
    if packs is not None:
        unknown = active - set(declared_packs)
        if unknown:
            raise ValueError(
                f"Requested unknown plugin pack(s) {sorted(unknown)}; "
                f"manifest declares {list(declared_packs)}."
            )

    def _values(block: str) -> frozenset[str]:
        node = doc.get(block) or {}
        return frozenset(node.get("values", []))

    macros_node = (doc.get("defaults_macros") or {}).get("vocabulary") or {}
    defaults_macros = {
        layer: frozenset(paths or []) for layer, paths in macros_node.items()
    }

    return EngineCapabilities(
        manifest_version=version,
        engine=EngineInfo(**(doc.get("engine") or {})),
        active_packs=active,
        stage_plugins=_plugin_map(doc.get("stage_plugins")),
        column_plugins=_plugin_map(doc.get("column_plugins")),
        stage_kind_map=_stage_kind_map(doc.get("stage_kinds")),
        unregistered=_unregistered_map(doc.get("known_unregistered")),
        load_modes=_values("load_modes"),
        merge_strategies=_values("merge_strategies"),
        stage_modes=_values("stage_modes"),
        incremental_filter_modes=_values("incremental_filter_modes"),
        defaults_macros=defaults_macros,
    )


@cache
def load_capabilities(
    path: str | None = None, *, packs: tuple[str, ...] | None = None
) -> EngineCapabilities:
    """Load, validate, and cache the engine capability manifest.

    ``path`` defaults to the bundled Delta-Gen manifest. ``packs`` restricts the
    registered set (e.g. ``("core",)`` for a non-Fabric runtime). Cached per
    ``(path, packs)`` — the manifest is immutable data shipped with the package.
    """
    manifest_path = Path(path) if path else default_manifest_path()
    doc = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    return build_capabilities(doc, packs=packs)
