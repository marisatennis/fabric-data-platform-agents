"""Tests for the `dp-plan` CLI — the propose/apply approval gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from data_platform_agents.discovery.repo._serde_catalog import dump_file
from data_platform_agents.planning import cli
from data_platform_agents.planning.planner import plan_backlog
from data_platform_agents.planning.schemas import ProposedBacklog


def _no_ado():
    raise AssertionError("ADO client must not be constructed")


@pytest.fixture
def catalog_file(tmp_path: Path, catalog) -> Path:
    path = tmp_path / "requirements-catalog.yaml"
    dump_file(path, catalog)
    return path


@pytest.fixture
def backlog_file(tmp_path: Path, catalog) -> Path:
    path = tmp_path / "backlog.json"
    path.write_text(plan_backlog(catalog).model_dump_json(indent=2), encoding="utf-8")
    return path


class TestPropose:
    def test_writes_backlog_and_previews(self, catalog_file, tmp_path, capsys):
        out = tmp_path / "out.json"
        rc = cli.main(["propose", str(catalog_file), "--out", str(out)])
        assert rc == 0
        assert out.exists()
        backlog = ProposedBacklog.model_validate_json(out.read_text())
        assert len(backlog.epics) == 2
        printed = capsys.readouterr().out
        assert "Epic" in printed and "Sales line" in printed

    def test_never_touches_ado(self, catalog_file, tmp_path, monkeypatch):
        monkeypatch.setattr(cli, "_ado_client", _no_ado)
        assert cli.main(["propose", str(catalog_file), "--out", str(tmp_path / "o.json")]) == 0


class TestApplyGate:
    def test_dry_run_creates_nothing(self, backlog_file, capsys, monkeypatch):
        monkeypatch.setattr(cli, "_ado_client", _no_ado)
        rc = cli.main(["apply", str(backlog_file), "--dry-run"])
        assert rc == 0
        assert "[dry-run]" in capsys.readouterr().out

    def test_refuses_without_yes(self, backlog_file, capsys, monkeypatch):
        monkeypatch.setattr(cli, "_ado_client", _no_ado)
        rc = cli.main(["apply", str(backlog_file)])
        assert rc == 2
        assert "Refusing" in capsys.readouterr().out

    def test_yes_creates_in_ado(self, backlog_file, capsys, monkeypatch, fake_ado):
        monkeypatch.setattr(cli, "_ado_client", lambda: fake_ado)
        rc = cli.main(["apply", str(backlog_file), "--yes", "--area-path", "X\\Y"])
        assert rc == 0
        assert len(fake_ado.calls) > 0
        assert all(c["area_path"] == "X\\Y" for c in fake_ado.calls)
        assert "Created" in capsys.readouterr().out


class TestNoSubcommand:
    def test_prints_help(self, capsys):
        assert cli.main([]) == 1
