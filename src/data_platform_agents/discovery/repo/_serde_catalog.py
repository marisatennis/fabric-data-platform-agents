"""Requirements-catalog serde.

The catalog is persisted as **YAML** — that's the structured contract the
agent reads and writes. The Markdown catalog (with the fact×dim×metric
matrix, owner columns, etc.) is a rendered *view* of the YAML for human
review and client sign-off; rendering lives in a separate concern (eventually
folded into the sign-off pack generator #55690).

This split matters because:

* Markdown tables in the templates use free-text summaries like
  ``"Q2.3a; transcript 2026-05-14 00:18:30"`` in the Source column. That's
  for humans, not parsers. The schemas require structured citations
  (discriminated union of QuestionnaireCitation / TranscriptCitation /
  EmailCitation). Round-tripping the human surface losslessly into the
  structured form is fragile.
* The agent only needs the structured form. Tools consume it; sub-agents
  reason over it. The Markdown rendering is one-way (structured → display).

File convention (v1): ``02-requirements/requirements-catalog.yaml``.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from ..schemas import RequirementsCatalog


class CatalogSerdeError(ValueError):
    """Wrapper for YAML parse errors with the file path in the message."""


def loads(yaml_text: str) -> RequirementsCatalog:
    """Parse a catalog YAML document into the typed model.

    Schema validation runs at this point; any invariant violation (missing
    citations on approved items, duplicate IDs, etc.) raises a pydantic
    ValidationError with the offending fields listed.
    """
    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError as e:
        raise CatalogSerdeError(f"YAML parse error: {e}") from e
    if not isinstance(data, dict):
        raise CatalogSerdeError(
            f"Catalog YAML must be a mapping at the top level; got {type(data).__name__}"
        )
    return RequirementsCatalog.model_validate(data)


def dumps(catalog: RequirementsCatalog) -> str:
    """Emit the catalog as canonical YAML.

    ``sort_keys=False`` so the model's field order is preserved (frontmatter
    first, then numbered sections). ``default_flow_style=False`` for the
    block-style YAML the agent and humans both prefer.
    """
    data = catalog.model_dump(
        mode="json",
        exclude_none=True,
        by_alias=True,
    )
    return yaml.safe_dump(
        data,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )


def load_file(path: Path) -> RequirementsCatalog:
    try:
        return loads(path.read_text(encoding="utf-8"))
    except CatalogSerdeError as e:
        raise CatalogSerdeError(f"{path}: {e}") from e


def dump_file(path: Path, catalog: RequirementsCatalog) -> None:
    path.write_text(dumps(catalog), encoding="utf-8")
