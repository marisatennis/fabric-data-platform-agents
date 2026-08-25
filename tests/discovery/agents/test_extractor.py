"""Tests for the discovery extraction sub-agent (#55682).

Two layers:
  - :func:`verify_citation` — the integrity guard, tested directly per artifact
    type (valid / hallucinated / mismatched / cross-type).
  - :class:`DiscoveryExtractor` — driven with a mocked runtime whose
    ``call_model`` returns a canned JSON payload, so we exercise parsing,
    the structural guard, the implied-rationale rule, drop-vs-strict, and the
    BaseAgent ``execute`` entry point — without a live model.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.discovery.agents import (
    DiscoveryExtractor,
    ExtractionResult,
    GuardViolation,
    verify_citation,
)
from data_platform_agents.discovery.normalizers import (
    NormalizedEmail,
    NormalizedTranscript,
    TranscriptTurn,
)
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EmailCitation,
    EngagementMeta,
    Owner,
    QuestionnaireCitation,
    QuestionnaireResponse,
    RequirementsCatalog,
    TranscriptCitation,
    UserStory,
)

TRANSCRIPT_URL = "https://sharepoint/sites/eng/transcript-2026-05-01.vtt"
QUOTE = "spot underperforming advisers by month-end"
TURN_TEXT = f"If I can {QUOTE} that would be a game changer."


# ----- fixtures -----------------------------------------------------------


@pytest.fixture
def transcript() -> NormalizedTranscript:
    return NormalizedTranscript(
        source_path="t.vtt",
        turns=[
            TranscriptTurn(
                speaker="Alex Hardy",
                start="00:01:23.450",
                end="00:01:28.100",
                text=TURN_TEXT,
            ),
            TranscriptTurn(
                speaker="Sam Patel",
                start="00:02:05.000",
                end="00:02:09.000",
                text="We are still deciding between the CRM and the finance system.",
            ),
        ],
    )


@pytest.fixture
def email() -> NormalizedEmail:
    return NormalizedEmail(
        message_id="<abc123@client.com>",
        from_address="cfo@client.com",
        to_addresses=["consultant@delivery-partner.com"],
        subject="Re: data sources",
        sent_at=datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc),
        body_text="Please treat the CRM as the single source of truth for clients.",
    )


@pytest.fixture
def questionnaire() -> QuestionnaireResponse:
    return QuestionnaireResponse(
        template_version="1.0",
        template_type="client-intake-questionnaire",
        submitted_by="CFO",
        submitted_on=date(2026, 5, 1),
        answers={"Q1.1": "We want monthly adviser performance.", "Q4.7": "CRM"},
    )


@pytest.fixture
def mock_runtime():
    runtime = MagicMock()
    runtime.get_agent_config = MagicMock(return_value={"model": "gpt-4o-test"})
    runtime.call_model = AsyncMock(
        return_value={"content": "{}", "tool_calls": None, "usage": {}}
    )
    return runtime


def _set_reply(runtime, payload: dict) -> None:
    runtime.call_model.return_value = {
        "content": json.dumps(payload),
        "tool_calls": None,
        "usage": {"total_tokens": 10},
    }


# =============================================================================
# verify_citation
# =============================================================================


class TestVerifyCitationTranscript:
    def test_valid(self, transcript):
        c = TranscriptCitation(
            sharepoint_url=TRANSCRIPT_URL, timestamp="00:01:23.450", quote=QUOTE
        )
        assert verify_citation(c, transcript, artifact_ref=TRANSCRIPT_URL) is None

    def test_valid_ignores_milliseconds(self, transcript):
        c = TranscriptCitation(
            sharepoint_url=TRANSCRIPT_URL, timestamp="00:01:23", quote=QUOTE
        )
        assert verify_citation(c, transcript, artifact_ref=TRANSCRIPT_URL) is None

    def test_wrong_url_rejected(self, transcript):
        c = TranscriptCitation(
            sharepoint_url="https://sharepoint/other.vtt",
            timestamp="00:01:23.450",
            quote=QUOTE,
        )
        reason = verify_citation(c, transcript, artifact_ref=TRANSCRIPT_URL)
        assert reason and "sharepoint_url" in reason

    def test_hallucinated_quote_rejected(self, transcript):
        c = TranscriptCitation(
            sharepoint_url=TRANSCRIPT_URL,
            timestamp="00:01:23.450",
            quote="we will standardise on Snowflake",
        )
        reason = verify_citation(c, transcript, artifact_ref=TRANSCRIPT_URL)
        assert reason and "not found" in reason

    def test_quote_at_wrong_timestamp_rejected(self, transcript):
        c = TranscriptCitation(
            sharepoint_url=TRANSCRIPT_URL, timestamp="00:02:05.000", quote=QUOTE
        )
        reason = verify_citation(c, transcript, artifact_ref=TRANSCRIPT_URL)
        assert reason and "timestamp" in reason

    def test_wrong_citation_type_rejected(self, transcript):
        c = EmailCitation(message_id="<x@y>", quote=QUOTE)
        reason = verify_citation(c, transcript, artifact_ref=TRANSCRIPT_URL)
        assert reason and "transcript citation" in reason


class TestVerifyCitationEmail:
    def test_valid(self, email):
        c = EmailCitation(
            message_id="<abc123@client.com>", quote="single source of truth"
        )
        assert verify_citation(c, email, artifact_ref="ref") is None

    def test_matches_subject(self, email):
        c = EmailCitation(message_id="<abc123@client.com>", quote="data sources")
        assert verify_citation(c, email, artifact_ref="ref") is None

    def test_wrong_message_id_rejected(self, email):
        c = EmailCitation(message_id="<other@client.com>", quote="single source")
        reason = verify_citation(c, email, artifact_ref="ref")
        assert reason and "message_id" in reason

    def test_quote_not_found_rejected(self, email):
        c = EmailCitation(message_id="<abc123@client.com>", quote="use Snowflake")
        reason = verify_citation(c, email, artifact_ref="ref")
        assert reason and "not found" in reason


class TestVerifyCitationQuestionnaire:
    def test_valid(self, questionnaire):
        # The Q-id alone is the citation — answers are keyed by id.
        c = QuestionnaireCitation(ref="Q4.7")
        assert verify_citation(c, questionnaire, artifact_ref="q.md") is None

    def test_unknown_qid_rejected(self, questionnaire):
        c = QuestionnaireCitation(ref="Q9.9")
        reason = verify_citation(c, questionnaire, artifact_ref="q.md")
        assert reason and "Q9.9" in reason


# =============================================================================
# DiscoveryExtractor
# =============================================================================


def _valid_transcript_citation() -> dict:
    return {
        "type": "transcript",
        "sharepoint_url": TRANSCRIPT_URL,
        "timestamp": "00:01:23.450",
        "quote": QUOTE,
    }


class TestExtractorHappyPath:
    def test_prompt_contains_exact_structural_contract(self, mock_runtime):
        prompt = DiscoveryExtractor(mock_runtime).system_prompt
        assert "source_id OR source_name" in prompt
        assert "source_silver_entity_names" in prompt
        assert "fact_name (required)" in prompt
        assert "emit it even when" in prompt

    @pytest.mark.asyncio
    async def test_live_catalogue_stories_are_included_as_semantic_context(
        self, mock_runtime, transcript
    ):
        """The extraction call must expose differently worded live requirements."""
        _set_reply(mock_runtime, {})
        catalog = RequirementsCatalog(
            frontmatter=CatalogFrontmatter(
                template_version="0.2",
                template_type="requirements-catalog",
                engagement=EngagementMeta(
                    client="Meridian",
                    project="DP",
                    start_date=date(2026, 5, 1),
                ),
                phase="use_case",
            ),
            user_stories=[
                UserStory(
                    id="US-001",
                    story="Provide a monthly regional performance pack",
                    use_case="UC-001",
                    owner=Owner(name="Alex", role="Sponsor"),
                )
            ],
        )

        await DiscoveryExtractor(mock_runtime).extract(
            transcript,
            engagement_id="ENG-1",
            artifact_ref=TRANSCRIPT_URL,
            catalog=catalog,
        )

        prompt = mock_runtime.call_model.call_args.kwargs["messages"][1]["content"]
        assert "US-001: Provide a monthly regional performance pack" in prompt

    @pytest.mark.asyncio
    async def test_keeps_valid_items_across_streams(self, mock_runtime, transcript):
        _set_reply(
            mock_runtime,
            {
                "stated_requirements": [
                    {"id": "REQ-1", "text": "Monthly adviser performance",
                     "confidence": 0.9, "citation": _valid_transcript_citation()}
                ],
                "implied_requirements": [
                    {"id": "IMP-1", "text": "Need an adviser dimension",
                     "inference_rationale": "performance is per-adviser",
                     "citation": _valid_transcript_citation()}
                ],
                "decisions": [],
                "open_questions": [
                    {"id": "OQ-1", "question": "CRM or finance system as source?",
                     "blocking": True,
                     "citation": {
                         "type": "transcript", "sharepoint_url": TRANSCRIPT_URL,
                         "timestamp": "00:02:05.000",
                         "quote": "still deciding between the CRM and the finance system"}}
                ],
            },
        )
        agent = DiscoveryExtractor(mock_runtime)
        result = await agent.extract(
            transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL
        )
        assert isinstance(result, ExtractionResult)
        assert result.artifact_kind == "transcript"
        assert result.model == "gpt-4o-test"
        assert len(result.stated_requirements) == 1
        assert len(result.implied_requirements) == 1
        assert len(result.open_questions) == 1
        assert result.open_questions[0].blocking is True
        assert result.dropped == []
        assert result.emitted_count == 3


class TestExtractorGuards:
    @pytest.mark.asyncio
    async def test_item_without_citation_is_dropped(self, mock_runtime, transcript):
        _set_reply(
            mock_runtime,
            {"stated_requirements": [{"id": "REQ-1", "text": "no citation here"}]},
        )
        agent = DiscoveryExtractor(mock_runtime)
        result = await agent.extract(
            transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL
        )
        assert result.stated_requirements == []
        assert len(result.dropped) == 1
        assert result.dropped[0].stream == "stated"

    @pytest.mark.asyncio
    async def test_hallucinated_citation_is_dropped(self, mock_runtime, transcript):
        bad = _valid_transcript_citation() | {"quote": "we will use Databricks"}
        _set_reply(
            mock_runtime,
            {"stated_requirements": [
                {"id": "REQ-1", "text": "x", "citation": bad}]},
        )
        agent = DiscoveryExtractor(mock_runtime)
        result = await agent.extract(
            transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL
        )
        assert result.stated_requirements == []
        assert "not found" in result.dropped[0].reason

    @pytest.mark.asyncio
    async def test_implied_without_rationale_is_dropped(self, mock_runtime, transcript):
        _set_reply(
            mock_runtime,
            {"implied_requirements": [
                {"id": "IMP-1", "text": "x", "citation": _valid_transcript_citation()}]},
        )
        agent = DiscoveryExtractor(mock_runtime)
        result = await agent.extract(
            transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL
        )
        assert result.implied_requirements == []
        assert "inference_rationale" in result.dropped[0].reason

    @pytest.mark.asyncio
    async def test_strict_raises_on_any_drop(self, mock_runtime, transcript):
        _set_reply(
            mock_runtime,
            {"stated_requirements": [{"id": "REQ-1", "text": "no citation"}]},
        )
        agent = DiscoveryExtractor(mock_runtime)
        with pytest.raises(GuardViolation):
            await agent.extract(
                transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL,
                strict=True,
            )

    @pytest.mark.asyncio
    async def test_unparseable_reply_fails_loudly(self, mock_runtime, transcript):
        mock_runtime.call_model.return_value = {
            "content": "I could not find anything useful.", "tool_calls": None,
        }
        agent = DiscoveryExtractor(mock_runtime)
        with pytest.raises(GuardViolation, match="no parseable JSON"):
            await agent.extract(
                transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL
            )

    @pytest.mark.asyncio
    async def test_token_truncated_reply_fails_loudly(self, mock_runtime, transcript):
        mock_runtime.call_model.return_value = {
            "content": '{"stated_requirements":[',
            "finish_reason": "max_tokens",
        }
        with pytest.raises(GuardViolation, match="finish_reason=max_tokens"):
            await DiscoveryExtractor(mock_runtime).extract(
                transcript, engagement_id="ENG-1", artifact_ref=TRANSCRIPT_URL
            )


class TestExtractorExecute:
    @pytest.mark.asyncio
    async def test_execute_requires_artifact_context(self, mock_runtime):
        agent = DiscoveryExtractor(mock_runtime)
        ctx = AgentContext(workflow_id="wf")
        result = await agent.execute(task="extract", context=ctx)
        assert result.status == AgentStatus.FAILED
        assert "requires" in result.error

    @pytest.mark.asyncio
    async def test_execute_returns_serializable_output(self, mock_runtime, transcript):
        _set_reply(
            mock_runtime,
            {"stated_requirements": [
                {"id": "REQ-1", "text": "x", "citation": _valid_transcript_citation()}]},
        )
        agent = DiscoveryExtractor(mock_runtime)
        ctx = AgentContext(workflow_id="wf", metadata={"engagement_id": "ENG-1"})
        ctx.artifacts["artifact"] = transcript
        ctx.artifacts["artifact_ref"] = TRANSCRIPT_URL
        result = await agent.execute(task="extract", context=ctx)
        assert result.status == AgentStatus.COMPLETED
        # output is JSON-serializable (mode="json")
        json.dumps(result.output)
        assert result.output["stated_requirements"][0]["id"] == "REQ-1"
        assert isinstance(result.artifacts["extraction_result"], ExtractionResult)

    @pytest.mark.asyncio
    async def test_questionnaire_round_trip(self, mock_runtime, questionnaire):
        _set_reply(
            mock_runtime,
            {"stated_requirements": [
                {"id": "REQ-1", "text": "Monthly adviser performance",
                 "citation": {"type": "questionnaire", "ref": "Q1.1"}}]},
        )
        agent = DiscoveryExtractor(mock_runtime)
        result = await agent.extract(
            questionnaire, engagement_id="ENG-1", artifact_ref="q.md"
        )
        assert result.artifact_kind == "questionnaire"
        assert len(result.stated_requirements) == 1
