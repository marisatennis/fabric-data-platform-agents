"""Tests for the discovery Teams bot (#55692).

Cards + manifest are pure and tested directly. The bot routing is tested
against a real Foundry coordinator wired to a mock runtime + a seeded
engagement repo (so the approval path actually writes TeamsCardEvidence to the
ADR). The Bot Framework HTTP host is deploy-time and not exercised here.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.foundry import (
    DiscoveryFoundryConfig,
    DiscoveryFoundryCoordinator,
)
from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    DecisionApprover,
    DecisionRecord,
    EngagementMeta,
    Owner,
    RequirementsCatalog,
)
from data_platform_agents.discovery.teams import (
    DiscoveryTeamsBot,
    approval_request_card,
    build_manifest,
)
from data_platform_agents.discovery.teams.cards import ADAPTIVE_CARD_CONTENT_TYPE


def proposed_decision() -> DecisionRecord:
    return DecisionRecord(
        id="D-0001", title="Use the CRM as the system of record", template_version="0.1",
        status="proposed", date_proposed=date(2026, 5, 1),
        proposer=Owner(name="Alex", role="Head"),
        approver=DecisionApprover(name="TBD", role="business", email="tbd@tbd.tbd"))


def make_engagement(root, eng="ENG-1") -> EngagementRepo:
    p = Path(root) / eng
    p.mkdir(parents=True, exist_ok=True)
    repo = EngagementRepo(p)
    repo.write_catalog(RequirementsCatalog(frontmatter=CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="M", project="P", start_date=date(2026, 5, 1)),
        phase="use_case")), writer="seed")
    repo.write_decision(proposed_decision(), "## Decision\nCRM is SoR", writer="seed")
    return repo


@pytest.fixture
def runtime():
    r = MagicMock()
    r.get_agent_config = MagicMock(return_value={"model": "gpt-test"})
    r.call_model = AsyncMock(return_value={"content": "Here's what the catalog says..."})
    return r


@pytest.fixture
def bot(tmp_path, runtime):
    make_engagement(tmp_path)
    cfg = DiscoveryFoundryConfig(project_endpoint="https://x", model_deployment="gpt-4o",
                                 engagements_root=str(tmp_path))
    coord = DiscoveryFoundryCoordinator(cfg, runtime=runtime)
    return DiscoveryTeamsBot(coord)


def _msg(text=None, value=None, eng="ENG-1", from_user=None):
    a = {"type": "message", "channelData": {"engagement_id": eng}}
    if text is not None:
        a["text"] = text
    if value is not None:
        a["value"] = value
    if from_user is not None:
        a["from"] = from_user
    return a


# ----- cards + manifest ---------------------------------------------------


def test_approval_card_has_approve_reject_submit():
    card = approval_request_card("D-0001", "Use the CRM as SoR")
    actions = card["actions"]
    assert {a["title"] for a in actions} == {"Approve", "Reject"}
    approve = next(a for a in actions if a["title"] == "Approve")
    assert approve["type"] == "Action.Submit"
    assert approve["data"] == {"action": "approve", "decision_id": "D-0001", "card_prompt": "Use the CRM as SoR"}


def test_manifest_shape():
    m = build_manifest(engagement_id="ENG-1", bot_app_id="app-123")
    assert m["id"] == "app-123"
    assert m["bots"][0]["botId"] == "app-123"
    assert "team" in m["bots"][0]["scopes"]
    assert m["channelData"]["engagement_id"] == "ENG-1"


# ----- message routing ----------------------------------------------------


@pytest.mark.asyncio
async def test_non_message_ignored(bot):
    assert await bot.process_activity({"type": "typing"}) == {}


@pytest.mark.asyncio
async def test_unlinked_channel_prompts_install(bot):
    out = await bot.process_activity({"type": "message", "text": "hi"})  # no engagement
    assert "install" in out["text"].lower()


@pytest.mark.asyncio
async def test_text_routes_to_chat(bot, runtime):
    out = await bot.process_activity(_msg(text="What's outstanding on the board pack?"))
    assert out["type"] == "message"
    assert "catalog says" in out["text"]            # the (mocked) chat answer
    # routed through chat_about_catalog with the engagement id
    sent = runtime.call_model.call_args.kwargs["messages"][1]["content"]
    assert "board pack" in sent.lower() or "QUESTION" in sent


# ----- approval via adaptive card -----------------------------------------


@pytest.mark.asyncio
async def test_card_approve_writes_teams_evidence(bot, tmp_path):
    out = await bot.process_activity(_msg(
        value={"action": "approve", "decision_id": "D-0001", "card_prompt": "Use the CRM as SoR"},
        from_user={"name": "Priya Shah", "aadObjectId": "aad-1", "email": "priya@client.com"}))
    assert out["attachments"][0]["contentType"] == ADAPTIVE_CARD_CONTENT_TYPE
    # the ADR is now approved with first-class Teams evidence
    repo = EngagementRepo(Path(tmp_path) / "ENG-1")
    rec, _ = repo.read_decision("D-0001")
    assert rec.status == "approved"
    assert rec.approver.name == "Priya Shah" and rec.approver.email == "priya@client.com"
    ev = rec.approval_evidence[0]
    assert ev.type == "teams-card" and ev.approver_aad_id == "aad-1"


@pytest.mark.asyncio
async def test_card_approve_without_email_not_finalised(bot, tmp_path):
    out = await bot.process_activity(_msg(
        value={"action": "approve", "decision_id": "D-0001"},
        from_user={"name": "Priya", "aadObjectId": "aad-1"}))  # no email
    assert "not finalised" in out["attachments"][0]["content"]["body"][0]["text"].lower()
    repo = EngagementRepo(Path(tmp_path) / "ENG-1")
    assert repo.read_decision("D-0001")[0].status == "proposed"   # untouched


@pytest.mark.asyncio
async def test_card_reject(bot, tmp_path):
    out = await bot.process_activity(_msg(
        value={"action": "reject", "decision_id": "D-0001"},
        from_user={"name": "Priya", "aadObjectId": "aad-1"}))
    assert "rejected" in out["attachments"][0]["content"]["body"][0]["text"].lower()
    repo = EngagementRepo(Path(tmp_path) / "ENG-1")
    assert repo.read_decision("D-0001")[0].status == "rejected"


@pytest.mark.asyncio
async def test_approval_request_builds_card_from_decision(bot):
    activity = bot.approval_request(engagement_id="ENG-1", decision_id="D-0001")
    card = activity["attachments"][0]["content"]
    assert any("Use the CRM as the system of record" in b.get("text", "") for b in card["body"])
