"""Pydantic schemas mirroring the four engagement templates.

Re-exports the public model surface so callers can write::

    from data_platform_agents.discovery.schemas import RequirementsCatalog

instead of reaching into the per-template module.
"""

from __future__ import annotations

from .catalog import (
    CatalogFrontmatter,
    DataQualityFinding,
    DecisionSummary,
    Dimension,
    EngagementMeta,
    Fact,
    Metric,
    NFR,
    OpenQuestion,
    PhaseSignoffMap,
    RequirementsCatalog,
    SilverEntity,
    Source,
    UseCase,
    UserStory,
    Volume,
)
from .common import (
    ApprovalMethod,
    CatalogStatus,
    DataClassification,
    DataQualityStatus,
    EmailCitation,
    ItemStatus,
    OpenQuestionStatus,
    Owner,
    Phase,
    QuestionnaireCitation,
    ReferenceCitation,
    SCDType,
    Severity,
    SourceCitation,
    TranscriptCitation,
)
from .decision import (
    ApprovalEvidence,
    DecisionApprover,
    DecisionRecord,
    DecisionStatus,
    EmailEvidence,
    MeetingEvidence,
    SignedDocEvidence,
    TeamsCardEvidence,
)
from .questionnaire import QuestionnaireResponse
from .signoff import SignOffCovers, SignOffPack, SignOffStatus, Signer

__all__ = [
    # catalog
    "CatalogFrontmatter",
    "DataQualityFinding",
    "DecisionSummary",
    "Dimension",
    "EngagementMeta",
    "Fact",
    "Metric",
    "NFR",
    "OpenQuestion",
    "PhaseSignoffMap",
    "RequirementsCatalog",
    "SilverEntity",
    "Source",
    "UseCase",
    "UserStory",
    "Volume",
    # common
    "ApprovalMethod",
    "CatalogStatus",
    "DataClassification",
    "DataQualityStatus",
    "EmailCitation",
    "ItemStatus",
    "OpenQuestionStatus",
    "Owner",
    "Phase",
    "QuestionnaireCitation",
    "ReferenceCitation",
    "SCDType",
    "Severity",
    "SourceCitation",
    "TranscriptCitation",
    # decision
    "ApprovalEvidence",
    "DecisionApprover",
    "DecisionRecord",
    "DecisionStatus",
    "EmailEvidence",
    "MeetingEvidence",
    "SignedDocEvidence",
    "TeamsCardEvidence",
    # questionnaire
    "QuestionnaireResponse",
    # signoff
    "SignOffCovers",
    "SignOffPack",
    "SignOffStatus",
    "Signer",
]
