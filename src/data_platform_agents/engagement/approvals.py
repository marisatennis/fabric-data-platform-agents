"""Typed durable approval contracts (#60431)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ApprovalOutcome(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ApprovalPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_id: str
    requested_role: str
    scope: str
    expires_after: timedelta = timedelta(days=7)


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: str
    policy_id: str
    engagement_id: str
    run_id: str
    node_id: str
    requested_role: str
    scope: str
    artifact_hashes: dict[str, str] = Field(min_length=1)
    requested_at: datetime
    expires_at: datetime

    @classmethod
    def create(
        cls,
        *,
        policy: ApprovalPolicy,
        engagement_id: str,
        run_id: str,
        node_id: str,
        artifact_hashes: dict[str, str],
        requested_at: datetime | None = None,
    ) -> ApprovalRequest:
        requested_at = requested_at or datetime.now(UTC)
        identity = "\0".join(
            [
                policy.policy_id,
                engagement_id,
                run_id,
                node_id,
                *[f"{key}:{artifact_hashes[key]}" for key in sorted(artifact_hashes)],
            ]
        )
        return cls(
            approval_id="approval:" + hashlib.sha256(identity.encode()).hexdigest(),
            policy_id=policy.policy_id,
            engagement_id=engagement_id,
            run_id=run_id,
            node_id=node_id,
            requested_role=policy.requested_role,
            scope=policy.scope,
            artifact_hashes=artifact_hashes,
            requested_at=requested_at,
            expires_at=requested_at + policy.expires_after,
        )


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: str
    outcome: ApprovalOutcome
    actor: str = Field(min_length=1)
    decided_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _system_owns_expiry(self) -> Self:
        if self.outcome == ApprovalOutcome.EXPIRED and self.actor != "system":
            raise ValueError("expired approvals must be recorded by actor 'system'")
        return self
