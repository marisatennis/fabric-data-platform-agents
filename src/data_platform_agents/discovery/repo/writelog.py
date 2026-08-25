"""Append-only write log for reproducibility.

Every catalog/decision/signoff/questionnaire write through
:class:`EngagementRepo` records one line in ``.engagement/writes.jsonl``. The
line captures who wrote it (sub-agent name), with which prompt version, and
the hashes of the upstream artifacts the write was derived from.

The point is reproducibility: "the agent changed UC-014's success criteria —
what transcript, what prompt, what model produced that?". Without this trail
we can't defend a catalog write against a client's "we never agreed to that"
challenge.

The log is **append-only**. It's never rewritten, never compacted.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ArtifactType = Literal["catalog", "decision", "signoff", "questionnaire"]

WRITELOG_RELPATH = Path(".engagement") / "writes.jsonl"


class WriteEntry(BaseModel):
    """One line of the write log.

    ``input_hashes`` is the list of SHA-256 hashes of the upstream artifacts
    (transcripts, emails, prior catalog states) the agent consumed to produce
    this write. The caller computes these; this module only records them.
    """

    model_config = ConfigDict(extra="ignore")

    timestamp: datetime
    artifact_type: ArtifactType
    artifact_path: str  # relative to repo root
    writer: str  # sub-agent name or 'human'
    prompt_version: str | None = None  # caller-supplied; None for human edits
    model: str | None = None  # e.g. 'gpt-4o', 'claude-sonnet-4-6'
    input_hashes: list[str] = Field(default_factory=list)
    note: str | None = None


class WriteLog:
    """Append-only JSONL log of writes."""

    def __init__(self, repo_root: Path) -> None:
        self._path = Path(repo_root) / WRITELOG_RELPATH

    @property
    def path(self) -> Path:
        return self._path

    def append(self, entry: WriteEntry) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = entry.model_dump_json(exclude_none=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def read(self) -> list[WriteEntry]:
        if not self._path.exists():
            return []
        entries: list[WriteEntry] = []
        for raw in self._path.read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            entries.append(WriteEntry.model_validate_json(raw))
        return entries

    def for_artifact(self, artifact_path: str) -> list[WriteEntry]:
        """All writes that touched this artifact, in order."""
        return [e for e in self.read() if e.artifact_path == artifact_path]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def sha256_text(text: str) -> str:
    """Convenience: SHA-256 of a UTF-8 string, as hex. Used by callers to
    hash transcript/email content before passing into ``input_hashes``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
