"""Tests for the discovery schemas (ADO #55679).

Covers each model's happy path plus the invariants the guards layer (#55677)
will rely on:

  - approved catalog items must carry ≥1 source citation
  - approved decisions must carry ≥1 approval_evidence AND date_decided
  - signed sign-off packs must have every signer's signed_at populated
  - duplicate IDs within a catalog group are rejected
  - status=superseded requires superseded_by
  - discriminated unions (SourceCitation, ApprovalEvidence) parse by `type`
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from data_platform_agents.discovery.schemas import (
    ApprovalEvidence,
    CatalogFrontmatter,
    DataQualityFinding,
    DecisionApprover,
    DecisionRecord,
    Dimension,
    EmailCitation,
    EmailEvidence,
    EngagementMeta,
    Fact,
    MeetingEvidence,
    Metric,
    NFR,
    OpenQuestion,
    Owner,
    PhaseSignoffMap,
    QuestionnaireCitation,
    QuestionnaireResponse,
    RequirementsCatalog,
    SignOffCovers,
    SignOffPack,
    SignedDocEvidence,
    Signer,
    SilverEntity,
    Source,
    SourceCitation,
    TranscriptCitation,
    UseCase,
    UserStory,
    Volume,
)


# ----- common -------------------------------------------------------------


class TestOwner:
    def test_minimal_valid(self):
        o = Owner(name="Jane Smith", role="Head of Sales")
        assert o.email is None

    def test_with_valid_email(self):
        o = Owner(name="Jane", role="Lead", email="jane@acme.com")
        assert o.email == "jane@acme.com"

    def test_blank_name_rejected(self):
        with pytest.raises(ValidationError):
            Owner(name="", role="Lead")

    def test_bad_email_rejected(self):
        with pytest.raises(ValidationError):
            Owner(name="Jane", role="Lead", email="not-an-email")


class TestSourceCitation:
    def test_questionnaire_parses(self):
        c = QuestionnaireCitation(ref="Q4.7")
        assert c.type == "questionnaire"
        assert c.ref == "Q4.7"

    def test_transcript_parses(self):
        c = TranscriptCitation(
            sharepoint_url="https://x/meeting.vtt",
            timestamp="00:42:15",
            quote="Yes, confirmed.",
        )
        assert c.type == "transcript"

    def test_email_parses(self):
        c = EmailCitation(message_id="<abc@x.com>", quote="approved")
        assert c.type == "email"

    def test_quote_required_on_transcript(self):
        with pytest.raises(ValidationError):
            TranscriptCitation(
                sharepoint_url="https://x", timestamp="00:01:00", quote=""
            )


# ----- catalog items ------------------------------------------------------


def _owner() -> Owner:
    return Owner(name="Jane", role="Lead", email="jane@acme.com")


def _qcite(ref: str = "Q1.1") -> SourceCitation:
    return QuestionnaireCitation(ref=ref)


class TestUseCase:
    def test_minimal_valid(self):
        uc = UseCase(
            id="UC-001",
            title="Adviser performance",
            audience="Sales leadership",
            sponsor=_owner(),
            success_criteria="Identify underperformers in <5min",
        )
        assert uc.status == "draft"

    def test_id_pattern_enforced(self):
        with pytest.raises(ValidationError):
            UseCase(
                id="UC-1",  # too few digits
                title="x",
                audience="x",
                sponsor=_owner(),
                success_criteria="x",
            )

    def test_approved_requires_citation(self):
        with pytest.raises(ValidationError, match="cannot be 'approved' with no source"):
            UseCase(
                id="UC-001",
                title="x",
                audience="x",
                sponsor=_owner(),
                success_criteria="x",
                status="approved",
            )

    def test_approved_with_citation_ok(self):
        UseCase(
            id="UC-001",
            title="x",
            audience="x",
            sponsor=_owner(),
            success_criteria="x",
            status="approved",
            source=[_qcite()],
        )


class TestUserStory:
    def test_minimal_valid(self):
        us = UserStory(
            id="US-014",
            story="As X I want Y so that Z",
            use_case="UC-001",
            owner=_owner(),
        )
        assert us.linked_metrics == []

    def test_approved_requires_citation(self):
        with pytest.raises(ValidationError):
            UserStory(
                id="US-014",
                story="x",
                use_case="UC-001",
                owner=_owner(),
                status="approved",
            )


class TestSource:
    def _source(self, **overrides):
        kwargs = dict(
            id="S-001",
            name="Salesforce CRM",
            business_owner=_owner(),
            technical_owner=_owner(),
            data_owner=_owner(),
        )
        kwargs.update(overrides)
        return Source(**kwargs)

    def test_minimal_valid(self):
        s = self._source()
        assert isinstance(s.volume, Volume)

    def test_all_three_owners_required(self):
        with pytest.raises(ValidationError):
            Source(id="S-001", name="x", business_owner=_owner(), technical_owner=_owner())

    def test_approved_requires_citation(self):
        with pytest.raises(ValidationError):
            self._source(status="approved")

    def test_volume_optional_fields(self):
        s = self._source(volume=Volume(largest_table_rows=1_000_000))
        assert s.volume.largest_table_rows == 1_000_000


class TestDataQualityFinding:
    def test_minimal_valid(self):
        # DQ has its own status enum (no 'approved') so the base citation check skips
        DataQualityFinding(
            id="DQ-001",
            source_id="S-001",
            issue="12% of client_ref null",
            severity="high",
            owner=_owner(),
            remediation="exclude where is_test=true",
        )

    def test_severity_enum_enforced(self):
        with pytest.raises(ValidationError):
            DataQualityFinding(
                id="DQ-001",
                source_id="S-001",
                issue="x",
                severity="extreme",  # not in enum
                owner=_owner(),
                remediation="x",
            )


class TestSilverEntity:
    def test_minimal_valid(self):
        SilverEntity(
            id="SE-001",
            name="client",
            grain="one row per client per effective date",
            data_owner=_owner(),
        )

    def test_scd_enum(self):
        with pytest.raises(ValidationError):
            SilverEntity(
                id="SE-001",
                name="client",
                grain="one row per X",
                scd="scd9",  # invalid
                data_owner=_owner(),
            )


class TestFactAndMetric:
    def test_metric_id_pattern(self):
        Metric(
            id="M-007",
            name="AUM",
            definition="sum(market_value)",
            metric_owner=_owner(),
        )
        # Variation suffix is allowed
        Metric(
            id="M-007a",
            name="AUM YTD",
            definition="x",
            metric_owner=_owner(),
        )

    def test_metric_bad_id(self):
        with pytest.raises(ValidationError):
            Metric(id="MM-007", name="x", definition="x", metric_owner=_owner())

    def test_fact_name_pattern(self):
        # Snake_case starting with f_
        Fact(
            name="f_monthly_adviser_aum",
            grain="per (adviser, product, month)",
            owner=_owner(),
        )
        with pytest.raises(ValidationError):
            Fact(name="MonthlyAUM", grain="x", owner=_owner())


class TestDimension:
    def test_valid(self):
        Dimension(
            id="D-001",
            name="d_client",
            grain="per client per effective range",
            data_owner=_owner(),
        )

    def test_name_must_start_d(self):
        with pytest.raises(ValidationError):
            Dimension(
                id="D-001",
                name="client",  # missing d_ prefix
                grain="x",
                data_owner=_owner(),
            )


class TestNFR:
    def test_valid(self):
        NFR(
            id="NFR-001",
            category="SLA",
            requirement="Daily refresh by",
            target="07:00 UK weekdays",
            owner=_owner(),
        )


class TestOpenQuestion:
    def test_valid(self):
        OpenQuestion(
            id="OQ-001",
            question="One source or two?",
            surfaced_from="Q4.1 vs transcript 00:42:15",
            phase_to_resolve_in="sources_quality",
        )

    def test_phase_enum(self):
        with pytest.raises(ValidationError):
            OpenQuestion(
                id="OQ-001",
                question="x",
                surfaced_from="x",
                phase_to_resolve_in="bogus",  # not a Phase
            )


# ----- top-level catalog --------------------------------------------------


def _frontmatter() -> CatalogFrontmatter:
    return CatalogFrontmatter(
        template_version="0.2",
        template_type="requirements-catalog",
        engagement=EngagementMeta(
            client="Acme", project="data-platform", start_date=date(2026, 5, 15)
        ),
        phase="use_case",
    )


class TestRequirementsCatalog:
    def test_empty_catalog_valid(self):
        c = RequirementsCatalog(frontmatter=_frontmatter())
        assert c.use_cases == []
        assert c.metrics == []
        assert c.frontmatter.phase == "use_case"

    def test_top_level_metrics_are_valid_requirements(self):
        """Metrics must exist before facts so modelling can derive fact designs."""
        metric = Metric(
            id="M-001",
            name="Revenue",
            definition="Sum of net sales",
            metric_owner=_owner(),
        )

        catalog = RequirementsCatalog(frontmatter=_frontmatter(), metrics=[metric])

        assert catalog.metrics == [metric]

    def test_duplicate_metric_ids_across_top_level_and_facts_are_rejected(self):
        """One requirement ID cannot describe two metrics during coexistence."""
        top_level_metric = Metric(
            id="M-001",
            name="Revenue",
            definition="Sum of net sales",
            metric_owner=_owner(),
        )
        nested_metric = Metric(
            id="M-001",
            name="Legacy revenue",
            definition="Legacy fact-local definition",
            metric_owner=_owner(),
        )
        fact = Fact(
            name="f_sales",
            grain="one row per sale",
            owner=_owner(),
            metrics=[nested_metric],
        )

        with pytest.raises(ValidationError, match="Duplicate IDs in metrics.*M-001"):
            RequirementsCatalog(
                frontmatter=_frontmatter(),
                metrics=[top_level_metric],
                facts=[fact],
            )

    def test_duplicate_use_case_ids_rejected(self):
        uc1 = UseCase(
            id="UC-001",
            title="a",
            audience="x",
            sponsor=_owner(),
            success_criteria="x",
        )
        uc2 = UseCase(
            id="UC-001",
            title="b",
            audience="x",
            sponsor=_owner(),
            success_criteria="x",
        )
        with pytest.raises(ValidationError, match="Duplicate IDs in use_cases"):
            RequirementsCatalog(frontmatter=_frontmatter(), use_cases=[uc1, uc2])

    def test_roundtrip_json(self):
        c = RequirementsCatalog(
            frontmatter=_frontmatter(),
            use_cases=[
                UseCase(
                    id="UC-001",
                    title="Adviser perf",
                    audience="Sales",
                    sponsor=_owner(),
                    success_criteria="x",
                )
            ],
        )
        data = c.model_dump_json()
        reloaded = RequirementsCatalog.model_validate_json(data)
        assert reloaded.use_cases[0].id == "UC-001"

    def test_phase_signoff_defaults_to_all_none(self):
        c = RequirementsCatalog(frontmatter=_frontmatter())
        m = c.frontmatter.phase_signoff
        assert m.use_case is None
        assert m.design_refinement is None


# ----- decision record ----------------------------------------------------


def _approver() -> DecisionApprover:
    return DecisionApprover(
        name="Jane Smith", role="business", email="jane@acme.com"
    )


def _email_evidence() -> ApprovalEvidence:
    return EmailEvidence(
        message_id="<abc@acme.com>",
        from_="jane@acme.com",
        received_at=datetime(2026, 5, 15, 14, 30, tzinfo=timezone.utc),
        quote="Confirmed — primary adviser only.",
    )


class TestDecisionRecord:
    def _base(self, **overrides):
        kwargs = dict(
            id="D-0042",
            title="Dedup clients to primary adviser",
            template_version="0.1",
            date_proposed=date(2026, 5, 14),
            proposer=_owner(),
            approver=_approver(),
        )
        kwargs.update(overrides)
        return DecisionRecord(**kwargs)

    def test_proposed_default(self):
        d = self._base()
        assert d.status == "proposed"
        assert d.approval_evidence == []

    def test_approved_requires_evidence(self):
        with pytest.raises(ValidationError, match="cannot be 'approved' with no approval_evidence"):
            self._base(status="approved", date_decided=date(2026, 5, 15))

    def test_approved_requires_date_decided(self):
        with pytest.raises(ValidationError, match="cannot be 'approved' without date_decided"):
            self._base(status="approved", approval_evidence=[_email_evidence()])

    def test_approved_ok_with_both(self):
        d = self._base(
            status="approved",
            date_decided=date(2026, 5, 15),
            approval_evidence=[_email_evidence()],
        )
        assert d.status == "approved"

    def test_date_consistency(self):
        with pytest.raises(ValidationError, match="before date_proposed"):
            self._base(
                status="approved",
                date_decided=date(2026, 5, 13),  # before proposed
                approval_evidence=[_email_evidence()],
            )

    def test_supersede_self_rejected(self):
        with pytest.raises(ValidationError, match="cannot supersede itself"):
            self._base(supersedes="D-0042")

    def test_superseded_requires_superseded_by(self):
        with pytest.raises(ValidationError, match="no superseded_by"):
            self._base(status="superseded")


class TestApprovalEvidence:
    def test_email_evidence_parses(self):
        e = EmailEvidence(
            message_id="<x@y>",
            from_="a@b.com",
            received_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            quote="ok",
        )
        assert e.type == "email"

    def test_meeting_evidence_parses(self):
        e = MeetingEvidence(
            meeting_id="2026-05-14-kickoff",
            timestamp="00:42:15",
            speaker="Jane",
            quote="Yes",
        )
        assert e.type == "meeting"

    def test_signed_doc_evidence_parses(self):
        e = SignedDocEvidence(
            signoff_id="SO-use_case-01",
            signer="Jane Smith",
            method="docusign",
            signed_at=date(2026, 5, 15),
            evidence_ref="04-evidence/signoffs/SO-use_case-01.pdf",
        )
        assert e.type == "signed-doc"


# ----- sign-off pack ------------------------------------------------------


def _signer(signed: bool = False) -> Signer:
    return Signer(
        name="Jane Smith",
        role="Business approver",
        email="jane@acme.com",
        signed_at=date(2026, 5, 20) if signed else None,
        method="docusign" if signed else None,
        evidence_ref="04-evidence/signoffs/SO-1.pdf" if signed else None,
    )


def _tech_signer(signed: bool = False) -> Signer:
    return Signer(
        name="John Doe",
        role="Technical approver",
        email="john@acme.com",
        signed_at=date(2026, 5, 21) if signed else None,
        method="docusign" if signed else None,
    )


class TestSignOffPack:
    def _base(self, **overrides):
        kwargs = dict(
            template_version="0.1",
            template_type="phase-signoff-pack",
            signoff_id="SO-use_case-01",
            phase="use_case",
            date_generated=date(2026, 5, 18),
            signers=[_signer(), _tech_signer()],
            covers=SignOffCovers(use_cases=["UC-001"]),
        )
        kwargs.update(overrides)
        return SignOffPack(**kwargs)

    def test_draft_default(self):
        p = self._base()
        assert p.status == "draft"

    def test_signed_requires_all_signers(self):
        with pytest.raises(ValidationError, match="status='signed' but"):
            self._base(
                status="signed",
                date_signed=date(2026, 5, 22),
                signers=[_signer(signed=True), _tech_signer(signed=False)],
            )

    def test_signed_requires_date_signed(self):
        with pytest.raises(ValidationError, match="requires date_signed"):
            self._base(
                status="signed",
                signers=[_signer(signed=True), _tech_signer(signed=True)],
            )

    def test_signed_ok(self):
        p = self._base(
            status="signed",
            date_signed=date(2026, 5, 22),
            signers=[_signer(signed=True), _tech_signer(signed=True)],
        )
        assert p.status == "signed"

    def test_partially_signed_requires_some_signed(self):
        with pytest.raises(ValidationError, match="no signers have signed_at"):
            self._base(status="partially-signed")

    def test_partially_signed_rejected_when_all_signed(self):
        with pytest.raises(ValidationError, match="status should be 'signed'"):
            self._base(
                status="partially-signed",
                signers=[_signer(signed=True), _tech_signer(signed=True)],
            )

    def test_issued_with_empty_covers_rejected(self):
        with pytest.raises(ValidationError, match="covers is empty"):
            self._base(status="issued", covers=SignOffCovers())

    def test_signer_signed_at_requires_method(self):
        with pytest.raises(ValidationError, match="signed_at is set but method"):
            Signer(
                name="x",
                role="Business approver",
                email="x@y.com",
                signed_at=date(2026, 5, 20),
                # no method
            )


# ----- questionnaire ------------------------------------------------------


class TestQuestionnaireResponse:
    def test_valid_question_ids(self):
        q = QuestionnaireResponse(
            template_version="0.1",
            template_type="client-intake-questionnaire",
            submitted_by="Jane",
            submitted_on=date(2026, 5, 15),
            answers={
                "Q1.1": "Sponsor name",
                "Q1.8": "Sales: Jane; Ops: John",
                "Q2.3a": "AUM by adviser",
                "Q4.7 (S-1)": {"refresh": "nightly"},
            },
        )
        assert q.answer("Q2.3a") == "AUM by adviser"

    def test_bad_question_id_rejected(self):
        with pytest.raises(ValidationError, match="Invalid question IDs"):
            QuestionnaireResponse(
                template_version="0.1",
                template_type="client-intake-questionnaire",
                submitted_by="Jane",
                submitted_on=date(2026, 5, 15),
                answers={"bad": "value"},
            )
