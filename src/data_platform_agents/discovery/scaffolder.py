"""Engagement-repo scaffolder.

Creates a fresh engagement directory from the templates under
``templates/engagement/`` at the repo root, seeded with a valid initial
catalog (phase=use_case, empty lists). Optionally initialises a git repo and
makes the first commit.

ADO push is deliberately *not* automated: creating the repo in the client's
ADO needs Project Admin perms that consultants typically don't have ahead of
time, and pushing uses the AAD-bearer auth pattern the consultant runs from
their shell. The scaffolder prints the exact push command the consultant
copies into the terminal — explicit and reviewable beats "magic that
sometimes works".

ADO #55678.
"""

from __future__ import annotations

import shutil
import subprocess
from datetime import date
from pathlib import Path

from .repo._serde_catalog import dump_file as dump_catalog
from .schemas import CatalogFrontmatter, EngagementMeta, RequirementsCatalog


class ScaffolderError(RuntimeError):
    """Raised for predictable, user-actionable scaffolder failures."""


# Relative location of templates/engagement/ from this file:
# src/data_platform_agents/discovery/scaffolder.py → ../../../templates/engagement
_TEMPLATES_RELPATH = Path("../../../templates/engagement")


def find_template_root(start: Path | None = None) -> Path:
    """Locate templates/engagement relative to this file.

    The templates ship in this repo, so we look at a fixed relative path
    rather than searching. ``start`` exists for tests that want to override.
    """
    base = Path(start) if start else Path(__file__).resolve().parent
    candidate = (base / _TEMPLATES_RELPATH).resolve()
    if not candidate.exists():
        raise ScaffolderError(
            f"Engagement templates not found at {candidate}. "
            f"Are you running outside the fabric-data-platform-agents repo?"
        )
    return candidate


def _initial_catalog(client: str, project: str, start_date: date) -> RequirementsCatalog:
    """The bare-minimum valid catalog the scaffolder seeds — frontmatter only."""
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2",
            template_type="requirements-catalog",
            engagement=EngagementMeta(
                client=client, project=project, start_date=start_date
            ),
            phase="use_case",
        )
    )


def _copy_templates(src: Path, dst: Path) -> list[Path]:
    """Copy templates/engagement → dst, returning the list of created paths."""
    dst.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    for source_path in src.rglob("*"):
        if source_path.is_dir():
            continue
        rel = source_path.relative_to(src)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target)
        created.append(target)
    return created


def _run_git(args: list[str], cwd: Path) -> None:
    """Run a git command in ``cwd``. Raises ScaffolderError on non-zero exit."""
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ScaffolderError(
            f"git {' '.join(args)} failed in {cwd}:\n{result.stderr.strip()}"
        )


def scaffold_engagement(
    *,
    target_dir: Path | str,
    client: str,
    project: str,
    start_date: date | None = None,
    template_root: Path | None = None,
    git_init: bool = True,
) -> Path:
    """Scaffold a fresh engagement repo at ``target_dir``.

    Args:
        target_dir: Where the new engagement lives. Must not exist.
        client: Client name (goes into catalog frontmatter and the README).
        project: Project name within the client.
        start_date: Engagement start date. Defaults to today.
        template_root: Override the templates location (tests use this).
        git_init: Whether to ``git init`` + first commit. Default True.

    Returns the resolved path to the new engagement directory.
    """
    if not client or not client.strip():
        raise ScaffolderError("client name cannot be empty")
    if not project or not project.strip():
        raise ScaffolderError("project name cannot be empty")

    target = Path(target_dir).resolve()
    if target.exists() and any(target.iterdir()):
        raise ScaffolderError(
            f"Target directory is not empty: {target}. "
            f"Refusing to scaffold over existing content."
        )

    start = start_date or date.today()
    template_src = template_root or find_template_root()

    # 1. Copy the template tree
    _copy_templates(template_src, target)

    # 2. Seed the structured catalog (phase=use_case, frontmatter populated)
    catalog_path = target / "02-requirements" / "requirements-catalog.yaml"
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    dump_catalog(catalog_path, _initial_catalog(client, project, start))

    # 3. Drop a small README so the engagement repo is self-describing
    readme = target / "README.md"
    readme.write_text(
        f"# {client} — {project}\n\n"
        f"Engagement repo scaffolded by `dp-agents discovery init` on {start.isoformat()}.\n\n"
        f"Source of truth:\n"
        f"- `02-requirements/requirements-catalog.yaml` — structured catalog (agent reads/writes)\n"
        f"- `03-decisions/records/` — one Markdown file per ADR\n"
        f"- `05-signoffs/` — per-phase sign-off packs\n"
        f"- `00-intake/responses/` — client questionnaire responses\n"
        f"- `.engagement/writes.jsonl` — write log (reproducibility trail)\n\n"
        f"Phase: `use_case` → `data_custodians` → `sources_quality` → `design_refinement` → `locked`\n",
        encoding="utf-8",
    )

    # 4. Optional git init + first commit
    if git_init:
        _run_git(["init"], cwd=target)
        _run_git(["add", "-A"], cwd=target)
        _run_git(
            [
                "-c",
                "user.name=dp-agents scaffolder",
                "-c",
                "user.email=noreply@delivery-partner-analytics.co.uk",
                "commit",
                "-m",
                f"Initial scaffold for {client} — {project}",
            ],
            cwd=target,
        )

    return target


def push_command(target_dir: Path, ado_org: str, ado_project: str, repo_name: str) -> str:
    """Return the exact shell command to push the engagement to ADO.

    Uses the AAD-bearer auth pattern (no PAT). The consultant copies this
    command into their shell. It assumes ``az login`` has already happened.
    """
    remote = f"https://dev.azure.com/{ado_org}/{ado_project}/_git/{repo_name}"
    return (
        f"cd '{target_dir}' && "
        f"git remote add origin '{remote}' && "
        f'TOKEN=$(az account get-access-token --resource '
        f"499b84ac-1321-427f-aa17-267ca6975798 --query accessToken -o tsv) && "
        f'git -c http.extraheader="AUTHORIZATION: bearer $TOKEN" '
        f"push -u origin main"
    )
