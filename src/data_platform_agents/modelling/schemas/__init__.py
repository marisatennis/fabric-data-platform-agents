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

__all__ = [
    "KeyRole",
    "EntityKind",
    "Cardinality",
    "LogicalColumn",
    "LogicalEntity",
    "Relationship",
    "LogicalModel",
]
