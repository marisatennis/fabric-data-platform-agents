"""Validate framework ``${defaults.*}`` references against engine capabilities.

The framework configuration and mapping templates teach agents which Delta-Gen
defaults macros they may emit.  Those references must come from the engine
capability manifest; otherwise a generated YAML can pass agent validation and
fail later during Spark macro expansion.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import yaml

from .capabilities import EngineCapabilities, load_capabilities

_DEFAULTS_TOKEN = re.compile(r"\$\{(defaults(?:\.[A-Za-z0-9_-]+)+)\}")
_LAYERS = ("gold", "silver")


class DefaultsVocabularyError(ValueError):
    """A framework default reference is absent from the engine manifest."""

    def __init__(
        self,
        unresolved: dict[str, frozenset[str]],
        allowed: dict[str, frozenset[str]],
    ) -> None:
        self.unresolved = unresolved
        self.allowed = allowed
        problems = "; ".join(
            f"${{{token}}} is not declared for {', '.join(sorted(layers))}"
            for token, layers in sorted(unresolved.items())
        )
        allowed_text = "; ".join(
            f"{layer}: {', '.join(f'${{{token}}}' for token in sorted(tokens))}"
            for layer, tokens in sorted(allowed.items())
        )
        super().__init__(
            f"Unresolvable Delta-Gen defaults reference(s): {problems}. "
            f"Allowed by the engine capability manifest: {allowed_text}."
        )


def extract_defaults_tokens(text: str) -> frozenset[str]:
    """Return normalized ``defaults.<path>`` tokens referenced in text."""
    return frozenset(_DEFAULTS_TOKEN.findall(text))


def settings_defaults_tokens(settings_path: Path) -> frozenset[str]:
    """Return the macro vocabulary taught by the framework settings.

    ``yaml_defaults.columns`` is copied into generated YAML as
    ``${defaults.columns.<name>}``.  Treating those keys as references makes
    drift visible even though settings stores their example values rather than
    spelling out each macro expression.
    """
    text = settings_path.read_text(encoding="utf-8")
    doc = yaml.safe_load(text) or {}
    columns = ((doc.get("yaml_defaults") or {}).get("columns") or {})
    taught_tokens = {f"defaults.columns.{name}" for name in columns}
    return extract_defaults_tokens(text) | taught_tokens


def validate_defaults_tokens(
    tokens: Iterable[str],
    *,
    layers: Iterable[str],
    capabilities: EngineCapabilities | None = None,
) -> None:
    """Raise when any token is unavailable in any target engine layer."""
    caps = capabilities or load_capabilities()
    target_layers = tuple(layers)
    allowed = {
        layer: caps.defaults_macros_for(layer)
        for layer in target_layers
    }
    unresolved: dict[str, frozenset[str]] = {}
    for token in set(tokens):
        missing_layers = frozenset(
            layer for layer, vocabulary in allowed.items() if token not in vocabulary
        )
        if missing_layers:
            unresolved[token] = missing_layers
    if unresolved:
        raise DefaultsVocabularyError(unresolved, allowed)


def check_framework_defaults(repo_root: Path) -> None:
    """Check settings and every shipped mapping template against the manifest."""
    settings_path = repo_root / "config" / "settings.yaml"
    validate_defaults_tokens(
        settings_defaults_tokens(settings_path),
        layers=_LAYERS,
    )

    templates_root = repo_root / "docs" / "mapping_templates"
    for template_path in sorted(templates_root.rglob("*")):
        if not template_path.is_file():
            continue
        tokens = extract_defaults_tokens(template_path.read_text(encoding="utf-8"))
        if not tokens:
            continue
        layer = template_path.stem if template_path.stem in _LAYERS else None
        validate_defaults_tokens(tokens, layers=(layer,) if layer else _LAYERS)
