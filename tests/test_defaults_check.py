"""Tests for framework defaults vocabulary drift (D4 / #58372)."""

from pathlib import Path

import pytest

from data_platform_agents.core.defaults_check import (
    DefaultsVocabularyError,
    check_framework_defaults,
    settings_defaults_tokens,
    validate_defaults_tokens,
)


def test_framework_defaults_resolve_against_engine_manifest():
    """CI must catch framework/engine drift before generated YAML reaches Spark."""
    repo_root = Path(__file__).parents[1]

    check_framework_defaults(repo_root)

    assert settings_defaults_tokens(repo_root / "config" / "settings.yaml") >= {
        "defaults.columns.default_string",
        "defaults.columns.default_int",
        "defaults.columns.default_decimal",
        "defaults.columns.default_date",
    }


def test_undeclared_settings_default_names_token_and_allowed_set(tmp_path):
    """An invented framework default must fail with the engine-supported choices."""
    settings = tmp_path / "settings.yaml"
    settings.write_text(
        "yaml_defaults:\n"
        "  columns:\n"
        "    default_timestamp: 1900-01-01T00:00:00\n",
        encoding="utf-8",
    )

    with pytest.raises(DefaultsVocabularyError) as exc:
        validate_defaults_tokens(
            settings_defaults_tokens(settings),
            layers=("silver",),
        )

    message = str(exc.value)
    assert "${defaults.columns.default_timestamp}" in message
    assert "${defaults.columns.default_int}" in message
    assert "${defaults.columns.default_decimal}" in message


def test_undeclared_macro_in_shipped_template_is_rejected(tmp_path):
    """Templates are executable guidance, so the repository scan must include them."""
    settings = tmp_path / "config" / "settings.yaml"
    settings.parent.mkdir()
    settings.write_text(
        "yaml_defaults:\n"
        "  columns:\n"
        "    default_string: Unknown\n",
        encoding="utf-8",
    )
    templates = tmp_path / "docs" / "mapping_templates"
    templates.mkdir(parents=True)
    (templates / "silver.md").write_text(
        "default: ${defaults.columns.default_boolean}\n",
        encoding="utf-8",
    )

    with pytest.raises(DefaultsVocabularyError, match="defaults.columns.default_boolean"):
        check_framework_defaults(tmp_path)
