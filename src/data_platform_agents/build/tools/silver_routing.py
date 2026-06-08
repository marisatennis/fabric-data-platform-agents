"""Silver-layer routing: validate source_system and compute YAML paths.

Silver YAMLs live one directory deep, keyed by `source_system`:

    datalake/inputs/silver/{source_system}/{name}.yaml

Gold YAMLs are routed by `target_schema` (dimension|fact) and are left to the
caller; this module owns the silver routing rules so they stay deterministic
and code-enforced rather than hidden in an LLM prompt.

The allowed `source_system` set is **per-engagement**, because each data
platform built from this agent framework has its own bronze layout (BM uses
`salesforce`/`sharepoint`; the Meridian sector accelerator uses `crm`/
`custodian`/`market`/`reference`/`targets`; future demos will add more).
Resolution order at import:

    1. ``SILVER_ALLOWED_SOURCE_SYSTEMS`` env var (comma-separated; for ad-hoc
       overrides in tests / verification scripts).
    2. ``silver.allowed_source_systems`` in ``config/settings.yaml``.
    3. ``DEFAULT_ALLOWED_SOURCE_SYSTEMS`` (BM shape) as a safe fallback.

ADO: #56292 (Silver routing + mapping-doc template — cross-cutting prereq).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

DEFAULT_ALLOWED_SOURCE_SYSTEMS: frozenset[str] = frozenset(
    {"salesforce", "sharepoint", "adls", "mapping", "transform"}
)

SILVER_INPUTS_SUBDIR = "datalake/inputs/silver"
SILVER_FILES_PREFIX = "inputs/silver"

_log = logging.getLogger(__name__)


class InvalidSourceSystemError(ValueError):
    """Raised when a silver mapping declares a source_system outside the allowed set."""


def _load_allowed_source_systems() -> frozenset[str]:
    """Resolve the engagement-specific allowed set.

    Env var > settings.yaml > BM default. Always lower-cased and stripped.
    """
    env = os.environ.get("SILVER_ALLOWED_SOURCE_SYSTEMS")
    if env:
        values = {p.strip().lower() for p in env.split(",") if p.strip()}
        if values:
            return frozenset(values)

    settings_path = (
        Path(__file__).resolve().parent.parent.parent.parent / "config" / "settings.yaml"
    )
    if settings_path.is_file():
        try:
            import yaml as _yaml
            data = _yaml.safe_load(settings_path.read_text()) or {}
            silver_cfg = (data.get("silver") or {})
            configured = silver_cfg.get("allowed_source_systems")
            if isinstance(configured, list) and configured:
                return frozenset(
                    str(v).strip().lower() for v in configured if str(v).strip()
                )
        except Exception as e:  # pragma: no cover — defensive
            _log.warning("silver_routing_config_load_failed", exc_info=e)

    return DEFAULT_ALLOWED_SOURCE_SYSTEMS


ALLOWED_SOURCE_SYSTEMS: frozenset[str] = _load_allowed_source_systems()


def validate_source_system(source_system: str | None) -> str:
    """Return the normalised source_system or raise InvalidSourceSystemError."""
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
