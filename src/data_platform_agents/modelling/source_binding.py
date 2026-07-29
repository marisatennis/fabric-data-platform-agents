"""Deterministically bind catalogue sources to profiler connector inputs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class BoundSource:
    """A catalogue source resolved to the inputs SourceProfiler will consume."""

    source_id: str
    connector: str
    tables: tuple[str, ...] = ()
    foreign_key_hints: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class UnresolvedSource:
    """A source that could not be safely bound and must be surfaced."""

    source_id: str
    name: str
    reason: str


@dataclass
class SourceBindingResult:
    bound: list[BoundSource] = field(default_factory=list)
    unresolved: list[UnresolvedSource] = field(default_factory=list)


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _normalise(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _fuzzy_manifest_key(
    source_name: str,
    manifest: Mapping[str, Mapping[str, Any]],
    *,
    cutoff: float,
) -> str | None:
    candidates = [
        key for key in manifest
        if not re.fullmatch(r"S-\d{3,}", key, flags=re.IGNORECASE)
    ]
    scored = sorted(
        (
            SequenceMatcher(None, _normalise(source_name), _normalise(key)).ratio(),
            key,
        )
        for key in candidates
    )
    if not scored or scored[-1][0] < cutoff:
        return None
    return scored[-1][1]


def resolve_source_bindings(
    sources: Iterable[Any],
    available_connectors: Mapping[str, Mapping[str, Any]],
    *,
    fuzzy_cutoff: float = 0.60,
) -> SourceBindingResult:
    """Bind every source, preferring explicit source-id/name manifest entries."""
    result = SourceBindingResult()
    for source in sources:
        source_id = str(
            _value(source, "source_id", _value(source, "id", ""))
        ).strip()
        source_name = str(_value(source, "name", "")).strip()

        manifest_key = None
        if source_id and source_id in available_connectors:
            manifest_key = source_id
        elif source_name and source_name in available_connectors:
            manifest_key = source_name
        elif source_name:
            manifest_key = _fuzzy_manifest_key(
                source_name,
                available_connectors,
                cutoff=fuzzy_cutoff,
            )

        if manifest_key is None:
            result.unresolved.append(
                UnresolvedSource(
                    source_id=source_id,
                    name=source_name,
                    reason="no explicit or fuzzy connector-manifest match",
                )
            )
            continue

        spec = available_connectors[manifest_key]
        connector = str(spec.get("connector") or "").strip()
        if not connector:
            result.unresolved.append(
                UnresolvedSource(
                    source_id=source_id,
                    name=source_name,
                    reason=f"manifest entry {manifest_key!r} has no connector",
                )
            )
            continue

        hints = spec.get("foreign_key_hints", spec.get("fk_hints", ())) or ()
        result.bound.append(
            BoundSource(
                source_id=source_id,
                connector=connector,
                tables=tuple(str(table) for table in spec.get("tables", ()) or ()),
                foreign_key_hints=tuple(dict(hint) for hint in hints),
            )
        )
    return result
