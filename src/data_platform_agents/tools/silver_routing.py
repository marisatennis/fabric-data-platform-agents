"""Silver-layer routing: validate source_system and compute YAML paths.

Silver YAMLs live one directory deep, keyed by `source_system`, mirroring the
BM Fabric Data Platform layout (the architecture reference, per
[[reference_repos]]):

    datalake/inputs/silver/{source_system}/{name}.yaml

Gold YAMLs are routed by `target_schema` (dimension|fact) and are left to the
caller; this module owns the silver routing rules so they stay deterministic
and code-enforced rather than hidden in an LLM prompt.

ADO: #56292 (Silver routing + mapping-doc template — cross-cutting prereq).
"""

from __future__ import annotations

from pathlib import Path

ALLOWED_SOURCE_SYSTEMS: frozenset[str] = frozenset(
    {"salesforce", "sharepoint", "adls", "mapping", "transform"}
)

SILVER_INPUTS_SUBDIR = "datalake/inputs/silver"
SILVER_FILES_PREFIX = "inputs/silver"


class InvalidSourceSystemError(ValueError):
    """Raised when a silver mapping declares a source_system outside the allowed set."""


def validate_source_system(source_system: str | None) -> str:
    """Return the normalised source_system or raise InvalidSourceSystemError.

    Allowed values: salesforce, sharepoint, adls, mapping, transform.
    """
    if not source_system or not isinstance(source_system, str):
        raise InvalidSourceSystemError(
            "source_system is required for silver tables "
            f"(got {source_system!r}); allowed: {sorted(ALLOWED_SOURCE_SYSTEMS)}"
        )
    normalised = source_system.strip().lower()
    if normalised not in ALLOWED_SOURCE_SYSTEMS:
        raise InvalidSourceSystemError(
            f"source_system {source_system!r} not in allowed set "
            f"{sorted(ALLOWED_SOURCE_SYSTEMS)}"
        )
    return normalised


def compute_silver_remote_path(name: str, source_system: str) -> str:
    """Files/-relative path for the silver YAML (used by FabricUploader)."""
    ss = validate_source_system(source_system)
    safe_name = _safe_name(name)
    return f"{SILVER_FILES_PREFIX}/{ss}/{safe_name}.yaml"


def compute_silver_local_path(
    repo_path: str | Path, name: str, source_system: str
) -> Path:
    """Absolute on-disk path for the silver YAML inside a data-platform repo."""
    ss = validate_source_system(source_system)
    safe_name = _safe_name(name)
    return Path(repo_path) / SILVER_INPUTS_SUBDIR / ss / f"{safe_name}.yaml"


def _safe_name(name: str) -> str:
    if not name or not isinstance(name, str):
        raise ValueError(f"table name is required (got {name!r})")
    stripped = name.strip()
    if "/" in stripped or "\\" in stripped or ".." in stripped:
        raise ValueError(f"table name {name!r} contains path separators")
    return stripped
