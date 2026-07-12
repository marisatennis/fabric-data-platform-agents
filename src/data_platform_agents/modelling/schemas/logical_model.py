"""Logical-model schema (#56412).

The physical-layer-independent model the Modeller produces from the approved
requirements (dimensions, facts, silver entities, metrics), reconciled against
profiled source schemas. Mirrors the ``logical_model:`` block the real Meridian
catalog carries — entities with typed, keyed columns plus the relationships
between facts and their conformed dimensions.

Kept in the modelling suite (not the discovery catalog schema, which drops
unknown keys via ``extra="ignore"``) so modelling owns its own contract. The
mapper (#56413) consumes this to emit the source-to-target mapping files.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...discovery.schemas.common import SCDType

#: The role a column plays in its entity. ``None`` = a plain descriptive
#: attribute. Aligns with the ``key:`` values in the Meridian logical_model.
KeyRole = Literal[
    "surrogate",   # generated surrogate PK
    "natural",     # business/natural key from the source
    "foreign",     # FK to a conformed dimension
    "scd2",        # SCD2 bookkeeping (Valid_From / Valid_To / Is_Current)
    "grain",       # part of the declared fact grain (e.g. a period column)
    "watermark",   # incremental-load watermark
]

EntityKind = Literal["dimension", "fact"]

Cardinality = Literal["one-to-one", "one-to-many", "many-to-one", "many-to-many"]


class LogicalColumn(BaseModel):
    """One column in a logical entity."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    data_type: str = Field(min_length=1)
    nullable: bool = True
    key: KeyRole | None = None
    measure: bool = False
    #: For a foreign key: ``"<entity>.<column>"`` it references.
    references: str | None = None
    #: Cross-links a known data-quality finding (e.g. ``"DQ-001"``).
    dq_flag: str | None = None
    description: str | None = None


class LogicalEntity(BaseModel):
    """A dimension or fact in the logical model."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(min_length=1, description="e.g. 'd_adviser' / 'f_aum_snapshot'")
    kind: EntityKind
    grain: str = Field(min_length=1)
    scd: SCDType = "none"
    source_silver_entity: str | None = None
    columns: list[LogicalColumn] = Field(default_factory=list)

    def column(self, name: str) -> LogicalColumn | None:
        return next((c for c in self.columns if c.name == name), None)

    def keys(self, role: KeyRole) -> list[LogicalColumn]:
        return [c for c in self.columns if c.key == role]


class Relationship(BaseModel):
    """A foreign-key relationship between two logical entities.

    Serializes with ``from_entity``/``to_entity``. (The Meridian catalog YAML
    uses bare ``from``/``to`` for the same fields; add ``serialization_alias`` if
    we later round-trip relationships through that YAML — not needed today, the
    modeller builds them from the catalog rather than parsing them back.)
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    from_entity: str = Field(min_length=1)
    from_column: str = Field(min_length=1)
    to_entity: str = Field(min_length=1)
    to_column: str = Field(min_length=1)
    cardinality: Cardinality = "many-to-one"


class LogicalModel(BaseModel):
    """The full logical model: entities + the relationships between them."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    generated_by: str = "modeller-agent (#56412)"
    note: str | None = None
    entities: list[LogicalEntity] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)

    def entity(self, entity_id: str) -> LogicalEntity | None:
        return next((e for e in self.entities if e.id == entity_id), None)

    @property
    def dimensions(self) -> list[LogicalEntity]:
        return [e for e in self.entities if e.kind == "dimension"]

    @property
    def facts(self) -> list[LogicalEntity]:
        return [e for e in self.entities if e.kind == "fact"]
