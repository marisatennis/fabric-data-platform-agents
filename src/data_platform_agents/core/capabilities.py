"""Typed loader for the engine defaults-capability contract."""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class EngineCapabilities(BaseModel):
    """Minimal engine contract needed before generated YAML reaches Fabric."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: int
    defaults_macros: dict[str, list[str]] = Field(default_factory=dict)

    def defaults_macros_for(self, layer: str) -> frozenset[str]:
        return frozenset(self.defaults_macros.get(layer, []))


@cache
def load_capabilities(path: str | Path | None = None) -> EngineCapabilities:
    manifest_path = (
        Path(path)
        if path is not None
        else Path(__file__).with_name("engine_capabilities") / "deltagen.yaml"
    )
    document = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    if document.get("manifest_version") != 1:
        raise ValueError(
            f"unsupported engine capability manifest version: {document.get('manifest_version')}"
        )
    return EngineCapabilities.model_validate(document)
