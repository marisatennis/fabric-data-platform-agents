"""Deterministic conceptual→logical model builder (#56412).

Turns the approved catalog's dimensions, facts and metrics into a
:class:`LogicalModel`: surrogate + natural keys, SCD2 bookkeeping on SCD2
dimensions, one foreign key + relationship per conformed dimension, a measure
column per metric, and a watermark. Descriptive attribute columns are pulled
from profiled source schemas when a profile is supplied and a source table
matches the entity's silver entity.

The structural skeleton (keys, SCD, FKs, measures) is derived deterministically
from the catalog — it is the physical-layer-independent shape the requirements
imply. Attribute enrichment is best-effort against the real profiled schema.
"""

from __future__ import annotations

from ..discovery.schemas import Dimension, Fact, RequirementsCatalog, SilverEntity
from .profiling.profiler import SourceProfileReport, TableProfile
from .schemas import (
    LogicalColumn,
    LogicalEntity,
    LogicalModel,
    Relationship,
)

# SQLite / generic source type → logical type.
_TYPE_MAP = {
    "TEXT": "string",
    "VARCHAR": "string",
    "CHAR": "string",
    "INTEGER": "bigint",
    "INT": "bigint",
    "BIGINT": "bigint",
    "REAL": "double",
    "FLOAT": "double",
    "DOUBLE": "double",
    "NUMERIC": "decimal(18,2)",
    "DECIMAL": "decimal(18,2)",
    "BOOLEAN": "boolean",
    "DATE": "date",
    "DATETIME": "timestamp",
    "TIMESTAMP": "timestamp",
}


def _pascal(snake: str) -> str:
    """``adviser_name`` → ``AdviserName``; ``f_aum_snapshot`` → ``FAumSnapshot``."""
    return "".join(part.capitalize() for part in snake.replace("-", "_").split("_") if part)


def _entity_base(name: str) -> str:
    """``d_adviser`` → ``Adviser``; ``f_aum_snapshot`` → ``AumSnapshot``."""
    stem = name
    for prefix in ("d_", "f_"):
        if stem.startswith(prefix):
            stem = stem[len(prefix):]
            break
    return _pascal(stem)


def _logical_type(source_type: str) -> str:
    upper = (source_type or "").upper()
    for token, mapped in _TYPE_MAP.items():
        if upper.startswith(token):
            return mapped
    return "string"


def _find_table(
    tables: dict[str, TableProfile], *candidates: str
) -> TableProfile | None:
    for candidate in candidates:
        if candidate and candidate in tables:
            return tables[candidate]
    return None


def _descriptive_columns(
    table: TableProfile, exclude: set[str]
) -> list[LogicalColumn]:
    """Non-key source columns → descriptive logical attributes."""
    columns: list[LogicalColumn] = []
    for col in table.columns:
        if col.name in exclude:
            continue
        columns.append(
            LogicalColumn(
                name=_pascal(col.name),
                data_type=_logical_type(col.data_type),
                nullable=col.declared_nullable and col.null_count > 0,
                description=f"From {table.table}.{col.name}",
            )
        )
    return columns


def _build_dimension(
    dim: Dimension,
    silver_by_id: dict[str, SilverEntity],
    tables: dict[str, TableProfile],
) -> LogicalEntity:
    base = _entity_base(dim.name)
    silver = silver_by_id.get(dim.source_silver_entity or "")
    business_key = silver.business_key if silver else []

    columns: list[LogicalColumn] = [
        LogicalColumn(
            name=f"{base}ID",
            data_type="string",
            nullable=False,
            key="surrogate",
            description="Surrogate PK",
        ),
        LogicalColumn(
            name=f"{base}NaturalID",
            data_type="string",
            nullable=False,
            key="natural",
            description=(
                f"Natural key ({', '.join(business_key)})"
                if business_key
                else "Natural/business key"
            ),
        ),
    ]

    # Descriptive attributes from the profiled source table (best-effort).
    table = _find_table(
        tables,
        silver.name if silver else "",
        base.lower(),
        dim.name.removeprefix("d_"),
    )
    if table is not None:
        columns.extend(_descriptive_columns(table, exclude=set(business_key)))

    if dim.scd == "scd2":
        columns.extend(
            [
                LogicalColumn(name="Valid_From", data_type="timestamp", nullable=False, key="scd2"),
                LogicalColumn(name="Valid_To", data_type="timestamp", nullable=True, key="scd2"),
                LogicalColumn(name="Is_Current", data_type="boolean", nullable=False, key="scd2"),
            ]
        )

    return LogicalEntity(
        id=dim.name,
        kind="dimension",
        grain=dim.grain,
        scd=dim.scd,
        source_silver_entity=dim.source_silver_entity,
        columns=columns,
    )


def _build_fact(fact: Fact) -> tuple[LogicalEntity, list[Relationship]]:
    base = _entity_base(fact.name)
    columns: list[LogicalColumn] = [
        LogicalColumn(
            name=f"{base}NaturalID",
            data_type="string",
            nullable=False,
            key="natural",
            description="Natural/business key",
        )
    ]
    relationships: list[Relationship] = []

    for dim_name in fact.conformed_dimensions:
        dbase = _entity_base(dim_name)
        fk_col = f"FK_{dbase}ID"
        ref = f"{dim_name}.{dbase}ID"
        columns.append(
            LogicalColumn(
                name=fk_col,
                data_type="string",
                nullable=False,
                key="foreign",
                references=ref,
            )
        )
        relationships.append(
            Relationship(
                from_entity=fact.name,
                from_column=fk_col,
                to_entity=dim_name,
                to_column=f"{dbase}ID",
                cardinality="many-to-one",
            )
        )

    for metric in fact.metrics:
        columns.append(
            LogicalColumn(
                name=_pascal(metric.name),
                data_type="decimal(18,2)",
                nullable=False,
                measure=True,
                description=metric.definition,
            )
        )

    columns.append(
        LogicalColumn(
            name="LastModifiedDate",
            data_type="timestamp",
            nullable=False,
            key="watermark",
        )
    )

    entity = LogicalEntity(
        id=fact.name,
        kind="fact",
        grain=fact.grain,
        source_silver_entity=(
            fact.source_silver_entities[0] if fact.source_silver_entities else None
        ),
        columns=columns,
    )
    return entity, relationships


def build_logical_model(
    catalog: RequirementsCatalog,
    profiles: SourceProfileReport | list[SourceProfileReport] | None = None,
) -> LogicalModel:
    """Build the logical model from the catalog, reconciled with profiled schemas."""
    if profiles is None:
        profile_list: list[SourceProfileReport] = []
    elif isinstance(profiles, SourceProfileReport):
        profile_list = [profiles]
    else:
        profile_list = list(profiles)

    tables: dict[str, TableProfile] = {
        t.table: t for report in profile_list for t in report.tables
    }
    silver_by_id = {se.id: se for se in catalog.silver_entities}

    entities: list[LogicalEntity] = []
    relationships: list[Relationship] = []

    for dim in catalog.dimensions:
        entities.append(_build_dimension(dim, silver_by_id, tables))

    silver_names = {entity.name.casefold().removeprefix("f_")
                    for entity in catalog.silver_entities}
    # A metric-less fact duplicating a same-named silver entity is ingestion
    # evidence, not an analytical contract. Standalone approved event facts
    # remain valid even before measures are enumerated.
    for fact in (
        item for item in catalog.facts
        if item.metrics or item.name.casefold().removeprefix("f_") not in silver_names
    ):
        entity, rels = _build_fact(fact)
        entities.append(entity)
        relationships.extend(rels)

    note = (
        "Column-level logical model derived from the approved dimensions/facts "
        "and reconciled with profiled source schemas."
    )
    return LogicalModel(entities=entities, relationships=relationships, note=note)
