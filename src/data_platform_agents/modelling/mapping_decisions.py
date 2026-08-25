"""Apply approved, engagement-scoped judgement overlays to MappingSpecs."""

from __future__ import annotations

from typing import Any

from ..discovery.schemas import RequirementsCatalog
from .schemas.mapping_spec import CustomBlock, FieldMapping, JoinEdge, MappingSpec, SourceRef


class MappingDecisionError(ValueError):
    pass


def apply_mapping_decisions(
    specs: list[MappingSpec],
    document: dict[str, Any] | None,
    catalog: RequirementsCatalog,
) -> list[MappingSpec]:
    """Apply only overlays backed by approved catalogue decision records."""
    if not document:
        return specs
    approved = {
        decision.id for decision in catalog.decision_log_index
        if decision.status.lower() == "approved"
    }
    overlays = document.get("overlays") or []
    by_target = {str(item.get("target_id")): item for item in overlays}
    result: list[MappingSpec] = []
    for spec in specs:
        overlay = by_target.get(spec.target_id)
        if overlay is None:
            result.append(spec)
            continue
        refs = set(overlay.get("approval_refs") or [])
        if not refs or not refs <= approved:
            raise MappingDecisionError(
                f"{spec.target_id}: overlay decisions must all be approved; "
                f"received {sorted(refs)}, approved {sorted(refs & approved)}"
            )

        fields = {field.target_field: field for field in spec.fields}
        for old_name, replacement in (overlay.get("field_overrides") or {}).items():
            if old_name not in fields:
                raise MappingDecisionError(
                    f"{spec.target_id}: field override target {old_name!r} does not exist"
                )
            fields[old_name] = FieldMapping.model_validate(replacement)

        custom = {f"custom.{item.name}": item for item in spec.custom}
        resolves = set(overlay.get("resolves") or [])
        unknown = resolves - set(custom)
        if unknown:
            raise MappingDecisionError(
                f"{spec.target_id}: overlay resolves unknown findings {sorted(unknown)}"
            )
        remaining = [item for key, item in custom.items() if key not in resolves]
        remaining.append(CustomBlock(
            name="approved_mapping_decision",
            reason=str(overlay.get("reason") or "Approved engagement mapping decision"),
            payload={"approval_ref": ",".join(sorted(refs))},
        ))
        updates: dict[str, Any] = {
            "fields": list(fields.values()),
            "custom": remaining,
        }
        if "sources" in overlay:
            updates["sources"] = [SourceRef.model_validate(item) for item in overlay["sources"]]
        if "joins" in overlay:
            updates["joins"] = [JoinEdge.model_validate(item) for item in overlay["joins"]]
        for key in ("load_mode", "watermark", "grain"):
            if key in overlay:
                updates[key] = overlay[key]
        result.append(MappingSpec.model_validate({**spec.model_dump(), **updates}))
    return result
