"""Tests for the engagement-repo scaffolder."""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from data_platform_agents.discovery.repo._serde_catalog import load_file as load_catalog
from data_platform_agents.discovery.scaffolder import (
    ScaffolderError,
    find_template_root,
    push_command,
    scaffold_engagement,
)


# ----- find_template_root -------------------------------------------------


class TestFindTemplateRoot:
    def test_default_location(self):
        root = find_template_root()
        assert root.is_dir()
        # The four template files should all be there.
        assert (root / "00-intake" / "questionnaire-template.md").exists()
        assert (
            root / "02-requirements" / "requirements-catalog-template.md"
        ).exists()
        assert (root / "03-decisions" / "decision-record-template.md").exists()
        assert (root / "05-signoffs" / "signoff-pack-template.md").exists()

    def test_missing_raises(self, tmp_path):
        with pytest.raises(ScaffolderError, match="not found"):
            find_template_root(start=tmp_path)


# ----- scaffold_engagement -----------------------------------------------


class TestScaffoldEngagement:
    def test_happy_path_produces_expected_tree(self, tmp_path):
        target = tmp_path / "acme"
        result = scaffold_engagement(
            target_dir=target,
            client="Acme Corp",
            project="data-platform",
            start_date=date(2026, 5, 15),
        )
        assert result == target.resolve()
        assert (target / "00-intake" / "questionnaire-template.md").exists()
        assert (
            target / "02-requirements" / "requirements-catalog-template.md"
        ).exists()
        assert (target / "02-requirements" / "requirements-catalog.yaml").exists()
        assert (target / "03-decisions" / "decision-record-template.md").exists()
        assert (target / "05-signoffs" / "signoff-pack-template.md").exists()
        assert (target / "README.md").exists()
        # git init ran
        assert (target / ".git").is_dir()

    def test_catalog_seed_is_valid_and_roundtrips(self, tmp_path):
        target = tmp_path / "acme"
        scaffold_engagement(
            target_dir=target,
            client="Acme Corp",
            project="data-platform",
            start_date=date(2026, 5, 15),
            git_init=False,
        )
        catalog = load_catalog(target / "02-requirements" / "requirements-catalog.yaml")
        assert catalog.frontmatter.engagement.client == "Acme Corp"
        assert catalog.frontmatter.engagement.project == "data-platform"
        assert catalog.frontmatter.engagement.start_date == date(2026, 5, 15)
        assert catalog.frontmatter.phase == "use_case"
        # All lists empty in the seed
        assert catalog.use_cases == []
        assert catalog.decision_log_index == []

    def test_readme_includes_client_and_project(self, tmp_path):
        target = tmp_path / "acme"
        scaffold_engagement(
            target_dir=target,
            client="Acme Corp",
            project="data-platform",
            git_init=False,
        )
        readme = (target / "README.md").read_text()
        assert "Acme Corp" in readme
        assert "data-platform" in readme

    def test_no_git_skips_git_init(self, tmp_path):
        target = tmp_path / "acme"
        scaffold_engagement(
            target_dir=target,
            client="Acme",
            project="dp",
            git_init=False,
        )
        assert not (target / ".git").exists()

    def test_git_commit_records_scaffold_message(self, tmp_path):
        target = tmp_path / "acme"
        scaffold_engagement(
            target_dir=target,
            client="Acme",
            project="dp",
        )
        result = subprocess.run(
            ["git", "log", "--format=%s"],
            cwd=target,
            capture_output=True,
            text=True,
        )
        assert "Initial scaffold for Acme — dp" in result.stdout

    def test_empty_client_rejected(self, tmp_path):
        with pytest.raises(ScaffolderError, match="client name"):
            scaffold_engagement(
                target_dir=tmp_path / "x", client="", project="dp", git_init=False
            )

    def test_empty_project_rejected(self, tmp_path):
        with pytest.raises(ScaffolderError, match="project name"):
            scaffold_engagement(
                target_dir=tmp_path / "x", client="Acme", project="", git_init=False
            )

    def test_existing_non_empty_target_rejected(self, tmp_path):
        target = tmp_path / "occupied"
        target.mkdir()
        (target / "something.txt").write_text("hello")
        with pytest.raises(ScaffolderError, match="not empty"):
            scaffold_engagement(
                target_dir=target, client="Acme", project="dp", git_init=False
            )

    def test_empty_existing_target_ok(self, tmp_path):
        target = tmp_path / "empty"
        target.mkdir()
        scaffold_engagement(
            target_dir=target, client="Acme", project="dp", git_init=False
        )
        assert (target / "README.md").exists()

    def test_default_start_date_is_today(self, tmp_path):
        target = tmp_path / "acme"
        before = date.today()
        scaffold_engagement(
            target_dir=target, client="Acme", project="dp", git_init=False
        )
        catalog = load_catalog(target / "02-requirements" / "requirements-catalog.yaml")
        after = date.today()
        assert before <= catalog.frontmatter.engagement.start_date <= after

    def test_custom_template_root(self, tmp_path):
        # Build a minimal alternate template tree.
        alt = tmp_path / "alt-templates"
        (alt / "00-intake").mkdir(parents=True)
        (alt / "00-intake" / "custom.md").write_text("custom template content")
        target = tmp_path / "engagement"
        scaffold_engagement(
            target_dir=target,
            client="Acme",
            project="dp",
            template_root=alt,
            git_init=False,
        )
        assert (target / "00-intake" / "custom.md").read_text() == "custom template content"


# ----- push_command -------------------------------------------------------


class TestPushCommand:
    def test_contains_expected_pieces(self, tmp_path):
        cmd = push_command(tmp_path, "example-org", "demo-data-platform", "acme-dp")
        assert str(tmp_path) in cmd
        assert "git remote add origin" in cmd
        assert "https://dev.azure.com/example-org/demo-data-platform/_git/acme-dp" in cmd
        assert "az account get-access-token" in cmd
        assert "AUTHORIZATION: bearer" in cmd
        assert "push -u origin main" in cmd


# ----- CLI integration ----------------------------------------------------


class TestCLIIntegration:
    def test_init_command_end_to_end(self, tmp_path):
        target = tmp_path / "engagement"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "data_platform_agents.cli",
                "discovery",
                "init",
                "--client",
                "Acme",
                "--project",
                "dp",
                "--target-dir",
                str(target),
                "--start-date",
                "2026-05-18",
                "--no-git",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        assert "Engagement scaffolded at" in result.stdout
        assert (target / "02-requirements" / "requirements-catalog.yaml").exists()

    def test_init_bad_start_date(self, tmp_path):
        target = tmp_path / "engagement"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "data_platform_agents.cli",
                "discovery",
                "init",
                "--client",
                "Acme",
                "--project",
                "dp",
                "--target-dir",
                str(target),
                "--start-date",
                "not-a-date",
                "--no-git",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "YYYY-MM-DD" in result.stdout

    def test_init_prints_push_command_when_ado_args_given(self, tmp_path):
        target = tmp_path / "engagement"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "data_platform_agents.cli",
                "discovery",
                "init",
                "--client",
                "Acme",
                "--project",
                "dp",
                "--target-dir",
                str(target),
                "--ado-org",
                "example-org",
                "--ado-project",
                "demo-data-platform",
                "--no-git",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "To push to ADO" in result.stdout
        assert "acme-dp" in result.stdout  # auto-slugified repo name
