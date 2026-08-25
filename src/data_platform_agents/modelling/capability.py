"""Capability audit for a transformation design (B3 / #58355).

The Mapper designs in the modelling vocabulary (:data:`.schemas.transform.StageKind`);
the engine runs a fixed, registered set. This module is the bridge: it audits a
:class:`~.schemas.transform.TransformationDesign` against the engine capability
manifest (:mod:`...core.capabilities`) so the Mapper cannot hand the build suite
a stage kind the engine will silently skip.

The invariant B3 states: *every stage kind the Mapper can emit maps to a
registered plugin (or a native feature / write policy), or is flagged
``unsupported`` in the emitted doc.* This module supplies both halves — the
:func:`audit_design` report the Mapper attaches to its result and renders
visibly, and the :func:`assert_design_supported` fail-fast a caller can wrap in
a ``try``/``except CapabilityMismatchError``.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..core.capabilities import (
    CapabilityMismatchError,
    EngineCapabilities,
    load_capabilities,
)
from .schemas.transform import TransformationDesign, TransformStage


@dataclass(frozen=True)
class UnsupportedConstruct:
    """One stage in the design the engine cannot run, with its typed error."""

    entity: str          # silver name / gold entity id
    stage: str           # stage name
    kind: str            # the offending StageKind
    error: CapabilityMismatchError

    def render_marker(self) -> str:
        """A loud, one-line marker for the emitted mapping doc."""
        return (
            f"> ⚠ **UNSUPPORTED** — stage `{self.stage}` (kind `{self.kind}`) has no "
            f"engine realisation and will NOT run. {self.error}"
        )


def audit_stage_chain(
    entity: str, stages: list[TransformStage], caps: EngineCapabilities | None = None
) -> list[UnsupportedConstruct]:
    """Audit one entity's stage chain against the manifest (never raises)."""
    caps = caps or load_capabilities()
    problems: list[UnsupportedConstruct] = []
    for st in stages:
        try:
            caps.check_stage_kind(st.kind, stage=st.name)
        except CapabilityMismatchError as exc:
            problems.append(
                UnsupportedConstruct(entity=entity, stage=st.name, kind=st.kind, error=exc)
            )
    return problems


def audit_design(
    design: TransformationDesign, caps: EngineCapabilities | None = None
) -> list[UnsupportedConstruct]:
    """Return every stage in ``design`` the engine cannot realise.

    Empty list = the whole design is runnable. Non-empty = the caller must mark
    those constructs unsupported in the doc (the Mapper) or reject the design
    (a fail-fast caller). Never raises — collecting all problems lets the doc
    show them together rather than one-at-a-time.
    """
    caps = caps or load_capabilities()
    problems: list[UnsupportedConstruct] = []
    for sd in design.silver:
        problems.extend(audit_stage_chain(sd.name, sd.stage_chain, caps))
    for gd in design.gold:
        problems.extend(audit_stage_chain(gd.entity_id, gd.stage_chain, caps))
    return problems


def assert_design_supported(
    design: TransformationDesign, caps: EngineCapabilities | None = None
) -> None:
    """Raise :class:`CapabilityMismatchError` on the first unsupported construct.

    The fail-fast complement to :func:`audit_design`. Raising the first
    problem's own typed error (rather than a wrapper) keeps the message specific
    — it already names the stage, the substitute, and the incident.
    """
    problems = audit_design(design, caps)
    if problems:
        raise problems[0].error
