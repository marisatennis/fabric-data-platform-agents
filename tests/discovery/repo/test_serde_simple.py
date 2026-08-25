"""Tests for the decision-record and sign-off-pack serdes.

These two are frontmatter-only — body is opaque. Tests cover happy-path
parse, round-trip stability, schema validation failures, and the EmailEvidence
alias quirk (``from`` in YAML, ``from_`` in Python).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from data_platform_agents.discovery.repo import _serde_decision, _serde_signoff
from data_platform_agents.discovery.schemas import (
    DecisionApprover,
    DecisionRecord,
    EmailEvidence,
    Owner,
    SignOffCovers,
    SignOffPack,
    Signer,
)


# ----- shared fixtures ----------------------------------------------------


def _owner() -> Owner:
    return Owner(name="Maria B", role="Lead consultant", email="maria@delivery-partner.com")


def _approver() -> DecisionApprover:
    return DecisionApprover(name="Jane Smith", role="business", email="jane@acme.com")


def _email_evidence() -> EmailEvidence:
    return EmailEvidence(
        message_id="<abc@acme.com>",
        from_="jane@acme.com",
        received_at=datetime(2026, 5, 15, 14, 30, tzinfo=timezone.utc),
        quote="Confirmed — primary adviser only.",
    )


# ----- decision-record serde ----------------------------------------------


class TestDecisionSerde:
    def _proposed(self) -> DecisionRecord:
        return DecisionRecord(
            id="D-0042",
            title="Dedup clients to primary adviser",
            template_version="0.1",
            date_proposed=date(2026, 5, 14),
            proposer=_owner(),
            approver=_approver(),
        )

    def _approved(self) -> DecisionRecord:
        return DecisionRecord(
            id="D-0042",
            title="Dedup clients to primary adviser",
            template_version="0.1",
            status="approved",
            date_proposed=date(2026, 5, 14),
            date_decided=date(2026, 5, 15),
            proposer=_owner(),
            approver=_approver(),
            affects_requirements=["SE-001", "M-007"],
            approval_evidence=[_email_evidence()],
        )

    def test_dump_then_load_proposed(self):
        rec = self._proposed()
        text = _serde_decision.dumps(rec)
        rec2, body = _serde_decision.loads(text)
        assert rec2 == rec
        assert body == ""

    def test_dump_then_load_approved_with_evidence(self):
        rec = self._approved()
        text = _serde_decision.dumps(rec)
        rec2, _ = _serde_decision.loads(text)
        assert rec2 == rec
        # The 'from_' field must appear as 'from' in the emitted YAML (alias)
        assert "from: jane@acme.com" in text
        assert "from_:" not in text

    def test_body_is_preserved(self):
        rec = self._proposed()
        body = "## Context\n\nSome prose.\n\n## Decision\n\nDo X.\n"
        text = _serde_decision.dumps(rec, body)
        _, body2 = _serde_decision.loads(text)
        assert body2 == body

    def test_invalid_frontmatter_raises(self):
        bad = "---\nid: not-a-decision-id\n---\nbody"
        with pytest.raises(ValidationError):
            _serde_decision.loads(bad)

    def test_file_io_roundtrip(self, tmp_path: Path):
        rec = self._approved()
        path = tmp_path / "D-0042.md"
        _serde_decision.dump_file(path, rec, body="## Rationale\n\nBecause.\n")
        rec2, body2 = _serde_decision.load_file(path)
        assert rec2 == rec
        assert "Because." in body2


# ----- sign-off pack serde ------------------------------------------------


class TestSignOffSerde:
    def _draft_pack(self) -> SignOffPack:
        return SignOffPack(
            template_version="0.1",
            template_type="phase-signoff-pack",
            signoff_id="SO-use_case-01",
            phase="use_case",
            date_generated=date(2026, 5, 18),
            signers=[
                Signer(
                    name="Jane Smith",
                    role="Business approver",
                    email="jane@acme.com",
                ),
                Signer(
                    name="John Doe",
                    role="Technical approver",
                    email="john@acme.com",
                ),
            ],
            covers=SignOffCovers(use_cases=["UC-001"]),
        )

    def _signed_pack(self) -> SignOffPack:
        return SignOffPack(
            template_version="0.1",
            template_type="phase-signoff-pack",
            signoff_id="SO-use_case-01",
            phase="use_case",
            date_generated=date(2026, 5, 18),
            date_issued=date(2026, 5, 19),
            date_signed=date(2026, 5, 22),
            status="signed",
            signers=[
                Signer(
                    name="Jane Smith",
                    role="Business approver",
                    email="jane@acme.com",
                    signed_at=date(2026, 5, 20),
                    method="docusign",
                    evidence_ref="04-evidence/signoffs/SO-1.pdf",
                ),
                Signer(
                    name="John Doe",
                    role="Technical approver",
                    email="john@acme.com",
                    signed_at=date(2026, 5, 21),
                    method="docusign",
                ),
            ],
            covers=SignOffCovers(use_cases=["UC-001"]),
        )

    def test_dump_then_load_draft(self):
        pack = self._draft_pack()
        text = _serde_signoff.dumps(pack)
        pack2, body = _serde_signoff.loads(text)
        assert pack2 == pack
        assert body == ""

    def test_dump_then_load_signed(self):
        pack = self._signed_pack()
        text = _serde_signoff.dumps(pack)
        pack2, _ = _serde_signoff.loads(text)
        assert pack2 == pack

    def test_invalid_pack_raises_on_load(self):
        # An issued pack must not have empty covers — the schema enforces this.
        bad = (
            "---\n"
            "template_version: '0.1'\n"
            "template_type: phase-signoff-pack\n"
            "signoff_id: SO-x-01\n"
            "phase: use_case\n"
            "date_generated: 2026-05-18\n"
            "status: issued\n"
            "signers:\n"
            "  - name: Jane\n"
            "    role: Business approver\n"
            "    email: j@a.com\n"
            "covers: {}\n"
            "---\n"
        )
        with pytest.raises(ValidationError, match="covers is empty"):
            _serde_signoff.loads(bad)

    def test_file_io_roundtrip(self, tmp_path: Path):
        pack = self._signed_pack()
        path = tmp_path / "SO.md"
        _serde_signoff.dump_file(path, pack, body="## Phase summary\n\nDone.\n")
        pack2, body2 = _serde_signoff.load_file(path)
        assert pack2 == pack
        assert "Done." in body2
