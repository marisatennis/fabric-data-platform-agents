"""Modelling-suite schemas (#56412).

The logical-model contract the Modeller produces and the mapper consumes.
"""

from __future__ import annotations

from .logical_model import (
    Cardinality,
    EntityKind,
    KeyRole,
    LogicalColumn,
    LogicalEntity,
    LogicalModel,
    Relationship,
)
from .mapping_spec import MappingSpec, MappingSpecPackage
from .semantic import (
    Additivity,
    Aggregation,
    CrossFilter,
    SemanticMeasure,
    SemanticModel,
    SemanticRelationship,
)
from .transform import (
    DimensionType,
    FactType,
    FKResolution,
    GoldDesign,
    JoinEdge,
    JoinType,
    LoadMode,
    SilverDesign,
    SourceRef,
    StageKind,
    TransformationDesign,
    TransformStage,
)

__all__ = [
    "KeyRole",
    "EntityKind",
    "Cardinality",
    "LogicalColumn",
    "LogicalEntity",
    "Relationship",
    "LogicalModel",
    "MappingSpec",
    "MappingSpecPackage",
    # transformation design
    "FactType",
    "DimensionType",
    "JoinType",
    "StageKind",
    "SourceRef",
    "JoinEdge",
    "TransformStage",
    "LoadMode",
    "SilverDesign",
    "FKResolution",
    "GoldDesign",
    "TransformationDesign",
    # semantic model
    "Aggregation",
    "Additivity",
    "CrossFilter",
    "SemanticMeasure",
    "SemanticRelationship",
    "SemanticModel",
]
