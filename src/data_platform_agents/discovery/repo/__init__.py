"""Engagement-repo tools — Markdown+YAML read/write with schema validation.

The discovery agent does not write to engagement files directly. Every read
parses through the pydantic schemas in :mod:`..schemas`; every write
re-serialises canonically and records prompt version + input artifact hashes
in the write log. Sub-agents call into :class:`EngagementRepo` and get typed
models in/out — they never see raw Markdown.

ADO #55675. Depends on the schemas from #55679.
"""

from __future__ import annotations

from . import _serde_catalog, _serde_decision, _serde_questionnaire, _serde_signoff
from .repo import (
    CATALOG_RELPATH,
    DECISIONS_DIR,
    QUESTIONNAIRE_DIR,
    SIGNOFFS_DIR,
    EngagementRepo,
    EngagementRepoError,
)
from .writelog import WRITELOG_RELPATH, WriteEntry, WriteLog, now_utc, sha256_text

__all__ = [
    "CATALOG_RELPATH",
    "DECISIONS_DIR",
    "EngagementRepo",
    "EngagementRepoError",
    "QUESTIONNAIRE_DIR",
    "SIGNOFFS_DIR",
    "WRITELOG_RELPATH",
    "WriteEntry",
    "WriteLog",
    "_serde_catalog",
    "_serde_decision",
    "_serde_questionnaire",
    "_serde_signoff",
    "now_utc",
    "sha256_text",
]
