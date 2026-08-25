"""Build typed MappingSpecs from Modelling's deterministic design artifacts."""

from __future__ import annotations

import re

from ..discovery.schemas import RequirementsCatalog, SilverEntity
from .mapping import _business_key, _source_field
from .profiling.profiler import SourceProfileReport, TableProfile
from .schemas import LogicalEntity, LogicalModel
from .schemas.mapping_spec import (
    CustomBlock,
    DQRule,
    FieldMapping,
    JoinEdge,
    MappingSpec,
    SourceRef,
    Stage,
)
from .schemas.transform import GoldDesign, SilverDesign, TransformationDesign


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _tokens(value: str) -> set[str]:
    return {token[:-1] if token.endswith("s") else token
            for token in _slug(value).split("_")}


def _reports(
    profiles: SourceProfileReport | list[SourceProfileReport] | None,
) -> list[SourceProfileReport]:
    if profiles is None:
        return []
    return [profiles] if isinstance(profiles, SourceProfileReport) else list(profiles)


def _match_profile(
    entity: SilverEntity, design: SilverDesign, reports: list[SourceProfileReport]
) -> TableProfile | None:
    """Resolve a physical table using routing, keys and name evidence."""
    candidates = [
        table for report in reports if report.system_name == design.source_system
        for table in report.tables
        if set(k.lower() for k in entity.business_key)
        <= {column.name.lower() for column in table.columns}
    ]
    if not candidates:
        return None
    entity_tokens = _tokens(entity.name)

    def score(table: TableProfile) -> tuple[int, int]:
        table_tokens = _tokens(table.table)
        return (len(entity_tokens & table_tokens), -abs(len(entity_tokens) - len(table_tokens)))

    ranked = sorted(candidates, key=score, reverse=True)
    if len(ranked) > 1 and score(ranked[0]) == score(ranked[1]):
        return None
    return ranked[0]


def _stage(stage) -> Stage | None:
    if stage.kind in {"base", "join", "lookup", "scd_history"}:
        return None
    plugins = {
        "dedupe": "dedupe_keep_last",
        "check_duplicates": "check_duplicates",
    }
    options = {"stage_plugin": plugins.get(stage.kind, stage.kind)}
    if stage.natural_keys:
        key = "partition_by" if stage.kind == "dedupe" else "natural_keys"
        options[key] = stage.natural_keys
    return Stage(kind=stage.name, options=options)


def _silver_spec(
    entity: SilverEntity,
    design: SilverDesign,
    reports: list[SourceProfileReport],
) -> MappingSpec:
    profile = _match_profile(entity, design, reports)
    custom: list[CustomBlock] = []
    if profile is None:
        custom.append(CustomBlock(
            name="physical_source_binding",
            reason="No unique profiled source table matches routing and business-key evidence",
            payload={"source_system": design.source_system},
        ))
        # Keep the contract structurally valid but unbuildable until approved.
        columns = entity.business_key or ["UNRESOLVED_SOURCE_COLUMN"]
        table = design.sources[0].table.split(".")[-1]
    else:
        columns = [column.name for column in profile.columns]
        table = profile.table
    fields = []
    for name in columns:
        role = "natural" if name in entity.business_key else (
            "watermark" if name == design.load_mode.watermark_column else "attribute"
        )
        data_type = "string"
        if profile is not None and profile.column(name) is not None:
            data_type = profile.column(name).data_type
        fields.append(FieldMapping(
            target_field=name,
            source_fields=[f"src.{name}"],
            data_type=data_type,
            role=role,
            nullable=role not in {"natural", "watermark"},
            partition=role == "watermark",
        ))
    joins = [
        JoinEdge(left=edge.left, right=edge.right, how=edge.join_type)
        for edge in design.join_graph
    ]
    if any(edge.inferred for edge in design.join_graph):
        custom.append(CustomBlock(
            name="inferred_consolidation_join",
            reason="The join exists but is not proven against both physical source schemas",
        ))
    return MappingSpec(
        target_id=f"silver.{design.source_system}.{design.name}",
        target_kind="silver_entity",
        layer="silver",
        grain=entity.grain,
        scd=entity.scd,
        sources=[SourceRef(alias="src", system=design.source_system, table=table)],
        load_mode=design.load_mode.mode,
        watermark=design.load_mode.watermark_column,
        fields=fields,
        joins=joins,
        stages=[item for stage in design.stage_chain if (item := _stage(stage))],
        dq_rules=[
            DQRule(field=key, check="not_null", action="reject")
            for key in entity.business_key
        ],
        custom=custom,
    )


def _gold_spec(
    entity: LogicalEntity,
    design: GoldDesign,
    catalog: RequirementsCatalog,
    overrides: dict[str, str],
    reports: list[SourceProfileReport],
) -> MappingSpec:
    sources = [
        SourceRef(
            alias=source.alias,
            system=source.table.split(".")[1] if source.table.count(".") >= 2 else "unknown",
            table=source.table,
        )
        for source in design.sources
    ]
    joins = [
        JoinEdge(left=edge.left, right=edge.right, how=edge.join_type)
        for edge in design.join_graph
    ]
    custom: list[CustomBlock] = []
    silver_by_id = {item.id: item for item in catalog.silver_entities}
    alias_columns: dict[str, set[str]] = {}
    for source, design_source in zip(sources, design.sources):
        silver = silver_by_id.get(design_source.silver_entity or "")
        if silver is None:
            continue
        silver_design = SilverDesign(
            silver_entity=silver.id,
            name=silver.name,
            source_system=source.system,
            grain=silver.grain,
        )
        profile = _match_profile(silver, silver_design, reports)
        if profile is not None:
            alias_columns[source.alias] = {column.name.lower() for column in profile.columns}
    if any(edge.inferred for edge in design.join_graph):
        custom.append(CustomBlock(
            name="inferred_consolidation_join",
            reason="The multi-source join key still needs explicit approval",
        ))

    for fk in design.fk_resolutions:
        if not any(source.alias == fk.dimension for source in sources):
            sources.append(SourceRef(
                alias=fk.dimension, system="dimension",
                table=f"gold.dimension.{fk.dimension}",
            ))
        fact_alias = design.sources[0].alias if design.sources else "src"
        joins.append(JoinEdge(
            kind="lookup",
            left=f"{fact_alias}.{fk.fact_key}",
            right=f"{fk.dimension}.{fk.dim_natural_key}",
            how=fk.join_type,
        ))
        if fk.inferred:
            custom.append(CustomBlock(
                name=f"inferred_lookup_{fk.fk_column}",
                reason=f"Lookup key for {fk.dimension} is not schema-proven",
            ))

    business_key = _business_key(entity, catalog)
    fields: list[FieldMapping] = []
    for column in entity.columns:
        role = column.key or ("measure" if column.measure else "attribute")
        if role == "surrogate":
            key = business_key[0] if business_key else "UNRESOLVED_NATURAL_KEY"
            matching = [alias for alias, cols in alias_columns.items() if key.lower() in cols]
            alias = matching[0] if len(matching) == 1 else sources[0].alias
            source_fields, generated = [], f"md5({alias}.{key})"
            if len(matching) != 1:
                custom.append(CustomBlock(
                    name=f"source_lineage_{column.name}",
                    reason=f"Natural-key source {key!r} is not uniquely proven",
                ))
        elif role == "foreign":
            dim, surrogate = (column.references or "UNRESOLVED.UNKNOWN").split(".", 1)
            source_fields, generated = [f"{dim}.{surrogate}"], None
        elif role == "scd2":
            source_fields, generated = [], "SYSTEM_MANAGED"
        else:
            raw = _source_field(column, business_key, overrides)
            matching = [alias for alias, cols in alias_columns.items() if raw.lower() in cols]
            alias = matching[0] if len(matching) == 1 else sources[0].alias
            source_fields, generated = [f"{alias}.{raw}"], None
            if len(matching) != 1:
                custom.append(CustomBlock(
                    name=f"source_lineage_{column.name}",
                    reason=(
                        f"Source column {raw!r} is "
                        + ("not present in profiled inputs" if not matching
                           else "present in multiple inputs")
                    ),
                    payload={"candidate_aliases": matching},
                ))
        fields.append(FieldMapping(
            target_field=column.name,
            source_fields=source_fields,
            generated=generated,
            data_type=column.data_type,
            role=role,
            nullable=column.nullable,
            default=("Unknown" if not column.nullable and column.data_type == "string" else None),
            references=column.references if role == "foreign" else None,
            partition=role == "watermark",
            dq_flag=column.dq_flag,
            notes=column.description,
        ))
    return MappingSpec(
        target_id=f"gold.{entity.kind}.{entity.id}",
        target_kind=entity.kind,
        layer="gold",
        grain=entity.grain,
        scd=entity.scd,
        sources=sources,
        load_mode=design.load_mode.mode,
        watermark=design.load_mode.watermark_column,
        fields=fields,
        joins=joins,
        stages=[item for stage in design.stage_chain if (item := _stage(stage))],
        dq_rules=[DQRule(field=column.name, check="not_null", action="reject")
                  for column in entity.columns if column.key == "natural"],
        custom=custom,
    )


def build_mapping_specs(
    model: LogicalModel,
    catalog: RequirementsCatalog,
    design: TransformationDesign,
    profiles: SourceProfileReport | list[SourceProfileReport] | None = None,
    overrides: dict[str, dict[str, str]] | None = None,
) -> list[MappingSpec]:
    """Emit silver and gold typed contracts from the same artifacts as markdown."""
    reports = _reports(profiles)
    silver_by_id = {entity.id: entity for entity in catalog.silver_entities}
    specs = [
        _silver_spec(silver_by_id[item.silver_entity], item, reports)
        for item in design.silver if item.silver_entity in silver_by_id
    ]
    overrides = overrides or {}
    for entity in model.entities:
        gold = design.gold_for(entity.id)
        if gold is not None:
            specs.append(_gold_spec(
                entity, gold, catalog, overrides.get(entity.id, {}), reports
            ))
    return specs
