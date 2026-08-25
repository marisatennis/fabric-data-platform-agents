"""Deterministic MappingSpec assessment and Delta Gen YAML compilation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import yaml

from ...modelling.schemas.mapping_spec import FieldMapping, MappingSpec


AssessmentStatus = Literal["proven", "assessed", "blocked"]


@dataclass(frozen=True)
class AssessmentFinding:
    status: AssessmentStatus
    subject: str
    reason: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class MappingAssessment:
    status: AssessmentStatus
    findings: tuple[AssessmentFinding, ...] = field(default_factory=tuple)

    @property
    def buildable(self) -> bool:
        return self.status != "blocked"


class MappingCompilationError(ValueError):
    """The mapping is ambiguous or outside the deterministic contract."""

    def __init__(self, assessment: MappingAssessment):
        self.assessment = assessment
        reasons = "; ".join(f"{f.subject}: {f.reason}" for f in assessment.findings)
        super().__init__(reasons or "mapping is not buildable")


def assess_mapping(spec: MappingSpec) -> MappingAssessment:
    """Classify the contract without guessing missing execution semantics."""
    findings: list[AssessmentFinding] = []
    aliases = {source.alias for source in spec.sources}
    consolidation = [join for join in spec.joins if join.kind == "consolidate"]
    lookups = [join for join in spec.joins if join.kind == "lookup"]
    lookup_aliases = {join.right.split(".", 1)[0] for join in lookups}
    data_source_aliases = aliases - lookup_aliases

    if len(data_source_aliases) > 1 and len(consolidation) < len(data_source_aliases) - 1:
        findings.append(AssessmentFinding(
            "blocked", "joins",
            "multi-source mapping does not declare every consolidation join",
            tuple(f"source alias: {alias}" for alias in sorted(data_source_aliases)),
        ))

    for field_mapping in spec.foreign_keys:
        target_alias = (field_mapping.references or "").split(".", 1)[0]
        if target_alias not in lookup_aliases:
            findings.append(AssessmentFinding(
                "blocked", field_mapping.target_field,
                f"foreign key lookup for {target_alias!r} is not explicitly declared",
            ))

    for field_mapping in spec.fields:
        if len(field_mapping.source_fields) > 1 and not field_mapping.generated:
            findings.append(AssessmentFinding(
                "blocked", field_mapping.target_field,
                "multiple source fields need an explicit deterministic expression",
                tuple(field_mapping.source_fields),
            ))
        values = [*field_mapping.source_fields]
        if field_mapping.generated:
            values.append(field_mapping.generated)
        if any("<" in value or ">" in value for value in values):
            findings.append(AssessmentFinding(
                "blocked", field_mapping.target_field,
                "mapping contains an unresolved placeholder",
            ))

    for custom in spec.custom:
        approval = str(custom.payload.get("approval_ref") or "").strip()
        status: AssessmentStatus = "assessed" if approval else "blocked"
        reason = custom.reason if approval else f"{custom.reason}; approval_ref is required"
        findings.append(AssessmentFinding(status, f"custom.{custom.name}", reason))

    if any(f.status == "blocked" for f in findings):
        status: AssessmentStatus = "blocked"
    elif any(f.status == "assessed" for f in findings):
        status = "assessed"
    else:
        status = "proven"
    return MappingAssessment(status, tuple(findings))


def _source_address(spec: MappingSpec, alias: str, system: str, table: str) -> dict:
    parts = table.split(".")
    if len(parts) == 3:
        catalog, schema, physical = parts
    elif len(parts) == 2:
        catalog, schema, physical = ("gold", parts[0], parts[1])
    elif spec.layer == "gold":
        catalog, schema, physical = ("gold", f"silver_{system}", table)
    else:
        catalog, schema, physical = ("silver", f"bronze_{system}", table)
    return {"name": alias, "catalog": catalog, "schema": schema, "table": physical}


def _column(spec: MappingSpec, item: FieldMapping) -> dict:
    column: dict = {
        "name": item.target_field,
        "data_type": item.data_type.lower(),
        "nullable": item.nullable,
    }
    if item.role == "natural":
        column["natural"] = True
    if item.default is not None:
        column["default"] = item.default
    expression = item.generated
    if expression is None and item.role == "foreign":
        expression = item.source_fields[0]
    if expression is not None:
        column["inputs"] = [{"expression": expression}]
    else:
        source = item.source_fields[0]
        if "." in source and source.split(".", 1)[0] in {s.alias for s in spec.sources}:
            alias, source = source.split(".", 1)
        else:
            alias = spec.sources[0].alias
        column["inputs"] = [{"source": alias, "column": source}]
    return column


def compile_mapping(spec: MappingSpec) -> str:
    """Compile a buildable typed contract into stable Delta Gen YAML."""
    assessment = assess_mapping(spec)
    if not assessment.buildable:
        raise MappingCompilationError(assessment)

    target_name = spec.target_id.split(".")[-1]
    target_schema = (
        spec.target_kind if spec.target_kind != "silver_entity"
        else spec.sources[0].system
    )
    optimisation: dict = {"load_mode": "overwrite" if spec.load_mode == "full" else "merge"}
    if spec.scd == "scd2":
        optimisation = {
            "load_mode": "merge",
            "merge_strategy": "scd_type2",
            "effective_date_col": "Valid_From",
            "end_date_col": "Valid_To",
            "current_flag_col": "Is_Current",
            "hash_columns": [
                f.target_field for f in spec.fields
                if f.role in {"attribute", "measure"}
            ],
        }
    elif spec.load_mode == "incremental":
        optimisation["merge_strategy"] = "update_changed"
        optimisation["hash_columns"] = [
            f.target_field for f in spec.fields
            if f.role not in {"natural", "surrogate", "watermark"}
        ]

    config: dict = {
        "name": target_name,
        "layer": spec.layer,
        "target_schema": target_schema,
        "description": spec.grain,
        "policies": {
            "optimisation": optimisation,
            "creation": {"notebook_name": f"{spec.layer}-template"},
            "orchestration": {
                "batch": 2 if spec.target_kind == "fact" else 1,
                "order": 1,
                "active": True,
            },
        },
        "dq": {
            "rejected_table": "${defaults.dq.rejected_table}",
            "duplicates_table": "${defaults.dq.duplicates_table}",
            "log_sample_size": "${defaults.dq.log_sample_size}",
        },
        "extensions": {"source_system": spec.target_kind},
        "sources": (
            [_source_address(spec, source.alias, source.system, source.table)
             for source in spec.sources]
            or [{"name": "src", "generated": True}]
        ),
    }
    if spec.layer == "silver":
        config["extensions"]["source_system"] = spec.sources[0].system
    if spec.load_mode == "incremental":
        config["incremental"] = {
            "filter_mode": "watermark",
            "source_watermark_column": spec.watermark,
            "watermark_column": spec.watermark,
        }

    joins = []
    for index, join in enumerate(spec.joins, start=1):
        right_alias, right_column = join.right.split(".", 1)
        joins.append({
            "name": right_alias,
            "type": join.how,
            "source": right_alias,
            "alias": right_alias,
            "conditions": [{
                "left": join.left,
                "right": right_column,
                "operator": "=",
            }],
        })
    stage: dict = {
        "name": "build_fact" if spec.target_kind == "fact" else "build_table",
        "mode": "transformation",
        "columns": [_column(spec, item) for item in spec.fields if item.role != "scd2"],
    }
    if joins:
        stage["joins"] = joins
    stages = [stage]
    for declared in spec.stages:
        if declared.kind in {"base", "transformation"}:
            continue
        stages.append({"name": declared.kind, "extensions": dict(declared.options)})
    config["stages"] = stages
    return yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
    if spec.layer == "silver" and not spec.sources:
        findings.append(AssessmentFinding(
            "blocked", "sources", "silver mappings require a physical source"
        ))
