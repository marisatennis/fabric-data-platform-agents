"""Tests for the `dp-eval` CLI."""

from __future__ import annotations

from pathlib import Path

from data_platform_agents.discovery.repo._serde_catalog import dumps
from data_platform_agents.evals.cli import main


def _write(path: Path, catalog) -> Path:
    path.write_text(dumps(catalog))
    return path


class TestCatalogCommand:
    def test_identical_exits_zero(self, golden, tmp_path, capsys):
        a = _write(tmp_path / "actual.yaml", golden)
        g = _write(tmp_path / "golden.yaml", golden)
        rc = main(["catalog", str(a), str(g)])
        assert rc == 0
        assert "PASS" in capsys.readouterr().out

    def test_difference_exits_one(self, golden, tmp_path, capsys):
        actual = golden.model_copy(update={"sources": golden.sources[:2]})
        a = _write(tmp_path / "actual.yaml", actual)
        g = _write(tmp_path / "golden.yaml", golden)
        rc = main(["catalog", str(a), str(g)])
        assert rc == 1
        assert "FAIL" in capsys.readouterr().out

    def test_no_subcommand_prints_help(self, capsys):
        rc = main([])
        assert rc == 1
        assert "dp-eval" in capsys.readouterr().out
