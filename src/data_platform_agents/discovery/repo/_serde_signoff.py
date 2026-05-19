"""Sign-off-pack serde.

Like the decision record, the pack is frontmatter-shaped — signers, covers,
status, dates. The body contains the §1-§6 prose tables that get populated by
the sign-off-pack generator (#55690). For now the body is opaque on round-trip
and the agent only writes through the frontmatter.
"""

from __future__ import annotations

from pathlib import Path

from ..schemas import SignOffPack
from . import frontmatter


def loads(text: str) -> tuple[SignOffPack, str]:
    """Parse a sign-off-pack Markdown document."""
    fm, body = frontmatter.split(text)
    pack = SignOffPack.model_validate(fm)
    return pack, body


def dumps(pack: SignOffPack, body: str = "") -> str:
    """Serialise a sign-off pack to a Markdown document."""
    fm = pack.model_dump(
        mode="json",
        exclude_none=True,
        by_alias=True,
    )
    return frontmatter.join(fm, body)


def load_file(path: Path) -> tuple[SignOffPack, str]:
    return loads(path.read_text(encoding="utf-8"))


def dump_file(path: Path, pack: SignOffPack, body: str = "") -> None:
    path.write_text(dumps(pack, body), encoding="utf-8")
