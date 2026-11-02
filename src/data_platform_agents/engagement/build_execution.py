"""Typed side-effect boundary for resumable per-table builds (#60430)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ..modelling.schemas.mapping_spec import MappingSpec


class BuildReceiptStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class TableBuildRequest(BaseModel):
    """Complete, typed input supplied to an external table-build adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    engagement_id: str
    run_id: str
    target_id: str
    table_name: str
    layer: str
    mapping_spec_id: str
    mapping_spec: MappingSpec
    idempotency_key: str

    @classmethod
    def create(
        cls,
        *,
        engagement_id: str,
        run_id: str,
        target_id: str,
        table_name: str,
        layer: str,
        mapping_spec_id: str,
        mapping_spec: MappingSpec,
    ) -> TableBuildRequest:
        identity = f"{engagement_id}\0{run_id}\0{target_id}\0{mapping_spec_id}"
        key = "table-build:" + hashlib.sha256(identity.encode()).hexdigest()
        return cls(
            engagement_id=engagement_id,
            run_id=run_id,
            target_id=target_id,
            table_name=table_name,
            layer=layer,
            mapping_spec_id=mapping_spec_id,
            mapping_spec=mapping_spec,
            idempotency_key=key,
        )


class TableBuildResult(BaseModel):
    """Result returned by a Fabric adapter; success requires verification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    succeeded: bool
    verified: bool = False
    external_run_id: str | None = None
    detail: str | None = None
    evidence: dict[str, str] = Field(default_factory=dict)


class BuildReceipt(BaseModel):
    """Durable evidence of one attempted idempotent table build."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: str
    target_id: str
    mapping_spec_id: str
    status: BuildReceiptStatus
    verified: bool
    external_run_id: str | None = None
    detail: str | None = None
    evidence: dict[str, str] = Field(default_factory=dict)
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class BuildReceiptPackage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    receipts: list[BuildReceipt] = Field(default_factory=list)


class TableBuildRunner(Protocol):
    """Injected adapter boundary; implementations may perform Fabric side effects."""

    async def execute(self, request: TableBuildRequest) -> TableBuildResult: ...
