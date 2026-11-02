"""Deterministic table dependency planning (#60432)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ..modelling.schemas.mapping_spec import MappingSpecPackage


class DependencyGraphError(ValueError):
    pass


class TableDependencyPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dependencies: dict[str, list[str]]
    waves: list[list[str]] = Field(min_length=1)


def build_dependency_plan(package: MappingSpecPackage) -> TableDependencyPlan:
    """Resolve package-local dependencies and return stable topological waves."""
    targets = {spec.target_id for spec in package.specs}
    dependencies: dict[str, set[str]] = {target: set() for target in targets}

    def resolve(reference: str, owner: str, *, required: bool) -> str | None:
        entity = reference.split(".", 1)[0]
        candidates = sorted(
            target
            for target in targets
            if target == reference
            or target == entity
            or target.endswith(f".{reference}")
            or target.endswith(f".{entity}")
        )
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise DependencyGraphError(
                f"{owner}: dependency {reference!r} is ambiguous: {candidates}"
            )
        if required:
            raise DependencyGraphError(
                f"{owner}: dependency {reference!r} has no target in mapping package"
            )
        return None

    for spec in package.specs:
        for source in spec.sources:
            # A source address may be external or an unresolved placeholder.
            # Only exact, unique package-local matches create scheduling edges;
            # declared foreign-key targets below are mandatory and fail closed.
            target = resolve(source.table, spec.target_id, required=False)
            if target and target != spec.target_id:
                dependencies[spec.target_id].add(target)
        for field in spec.foreign_keys:
            target = resolve(field.references or "", spec.target_id, required=True)
            if target != spec.target_id:
                dependencies[spec.target_id].add(target)

    remaining = {target: set(values) for target, values in dependencies.items()}
    waves: list[list[str]] = []
    completed: set[str] = set()
    while remaining:
        wave = sorted(target for target, needs in remaining.items() if needs <= completed)
        if not wave:
            cycle = {target: sorted(needs) for target, needs in sorted(remaining.items())}
            raise DependencyGraphError(f"mapping package contains a dependency cycle: {cycle}")
        waves.append(wave)
        completed.update(wave)
        for target in wave:
            del remaining[target]

    return TableDependencyPlan(
        dependencies={target: sorted(values) for target, values in sorted(dependencies.items())},
        waves=waves,
    )
