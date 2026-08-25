"""Discovery Teams bot (#55692).

An Azure Bot Service bot (no Copilot Studio) that fronts the discovery Foundry
coordinator in a Teams channel. Routes free-text messages to the conversational
surface (``chat_about_catalog``) and posts adaptive cards for decision
approvals — a card Approve click is captured as first-class
:class:`TeamsCardEvidence` and finalizes the ADR.

This module is the *logic* — message routing, card handling, manifest. The Bot
Framework HTTP host (aiohttp + BotFrameworkAdapter, JWT auth) is a thin
deploy-time wrapper that calls :meth:`process_activity`; it's lazy/optional so
this imports and tests without the botbuilder SDK installed.

Multi-tenancy: the bot is installed per engagement (see :func:`build_manifest`),
so the engagement_id is bound at install and carried on every turn (resolved
from ``channelData`` or an injected conversation→engagement map).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog

from ..agents import DecisionTracker
from ..schemas import DecisionApprover, TeamsCardEvidence
from .cards import approval_request_card, as_attachment, info_card

logger = structlog.get_logger()


def _message_activity(text: str) -> dict[str, Any]:
    return {"type": "message", "text": text}


def _card_activity(card: dict[str, Any]) -> dict[str, Any]:
    return {"type": "message", "attachments": [as_attachment(card)]}


class DiscoveryTeamsBot:
    """Routes Teams activities to the discovery coordinator + approval flow."""

    def __init__(self, coordinator, *, conversation_engagement: dict[str, str] | None = None) -> None:
        self.coordinator = coordinator
        self.log = logger.bind(component="discovery_teams_bot")
        # conversation id -> engagement id (when the bot serves several channels)
        self._conv_engagement = conversation_engagement or {}
        self._tracker = DecisionTracker(coordinator._runtime)

    # ---- inbound activity dispatch -------------------------------------

    async def process_activity(self, activity: dict[str, Any]) -> dict[str, Any]:
        """Entry point the Bot Framework host calls per turn. Returns the reply
        activity (text or card)."""
        if activity.get("type") != "message":
            return {}  # ignore typing/conversationUpdate/etc.
        engagement_id = self._engagement_for(activity)
        if not engagement_id:
            return _message_activity(
                "This channel isn't linked to a discovery engagement yet — ask your consultant to install the bot via the engagement manifest.")
        value = activity.get("value")
        if value:  # an Adaptive Card Action.Submit
            return await self.on_card_submit(engagement_id=engagement_id, data=value,
                                             from_user=activity.get("from", {}))
        text = (activity.get("text") or "").strip()
        if not text:
            return {}
        return await self.on_message(engagement_id=engagement_id, text=text)

    def _engagement_for(self, activity: dict[str, Any]) -> str | None:
        cd = activity.get("channelData") or {}
        if cd.get("engagement_id"):
            return cd["engagement_id"]
        conv = (activity.get("conversation") or {}).get("id")
        return self._conv_engagement.get(conv)

    # ---- conversational route ------------------------------------------

    async def on_message(self, *, engagement_id: str, text: str) -> dict[str, Any]:
        out = await self.coordinator.handle_tool_call(
            "chat_about_catalog", {"engagement_id": engagement_id, "question": text})
        if "error" in out:
            return _message_activity(f"Sorry — I couldn't answer that ({out['error']}).")
        return _message_activity(out.get("answer") or "(no answer)")

    # ---- approval route (adaptive card Action.Submit) ------------------

    async def on_card_submit(self, *, engagement_id: str, data: dict[str, Any],
                             from_user: dict[str, Any]) -> dict[str, Any]:
        action = data.get("action")
        decision_id = data.get("decision_id")
        if not decision_id or action not in ("approve", "reject"):
            return _message_activity("Unrecognised card action.")
        repo = self.coordinator.repo_for(engagement_id)

        if action == "reject":
            try:
                self._tracker.reject(decision_id, repo=repo)
            except Exception as exc:
                return _message_activity(f"Couldn't reject {decision_id}: {exc}")
            return _card_activity(info_card("Decision rejected", f"{decision_id} marked rejected."))

        # approve — needs a real approver (a resolvable email), per the
        # approve guard. We never fabricate an approver.
        name = from_user.get("name")
        aad_id = from_user.get("aadObjectId")
        email = from_user.get("email") or from_user.get("userPrincipalName")
        if not (name and aad_id and email):
            return _card_activity(info_card(
                "Approval not finalised",
                f"Recorded your intent to approve {decision_id}, but I couldn't resolve your "
                f"work email from Teams to record a named approver. Your consultant can finalise it."))
        evidence = TeamsCardEvidence(
            approver_aad_id=aad_id, approver_name=name, approver_email=email,
            responded_at=datetime.now(timezone.utc),
            conversation_id=data.get("conversation_id"),
            card_prompt=data.get("card_prompt") or f"Approve {decision_id}")
        approver = DecisionApprover(name=name, role="business", email=email)
        try:
            self._tracker.approve(decision_id, repo=repo, approval_evidence=[evidence],
                                  date_decided=evidence.responded_at.date(), approver=approver)
        except Exception as exc:
            return _card_activity(info_card("Approval failed", f"Couldn't approve {decision_id}: {exc}"))
        return _card_activity(info_card(
            "Decision approved", f"{decision_id} approved by {name}. Recorded as evidence on the ADR."))

    # ---- outbound: post an approval request ----------------------------

    def approval_request(self, *, engagement_id: str, decision_id: str) -> dict[str, Any]:
        """Build the proactive card activity to post when a decision needs sign-off."""
        repo = self.coordinator.repo_for(engagement_id)
        record, _ = repo.read_decision(decision_id)
        card = approval_request_card(decision_id, record.title)
        return _card_activity(card)


def build_manifest(*, engagement_id: str, bot_app_id: str,
                   bot_name: str = "Discovery Assistant") -> dict[str, Any]:
    """Per-engagement Teams app manifest installing the bot in the engagement
    channel. ``bot_app_id`` is the Azure Bot/AAD app id."""
    return {
        "$schema": "https://developer.microsoft.com/en-us/json-schemas/teams/v1.16/MicrosoftTeams.schema.json",
        "manifestVersion": "1.16",
        "version": "1.0.0",
        "id": bot_app_id,
        "packageName": f"com.delivery-partner.discovery.{engagement_id.lower()}",
        "developer": {
            "name": "Delivery Partner UK",
            "websiteUrl": "https://delivery-partner.com",
            "privacyUrl": "https://delivery-partner.com/privacy",
            "termsOfUseUrl": "https://delivery-partner.com/terms",
        },
        "name": {"short": f"Discovery — {engagement_id}",
                 "full": f"Fabric discovery assistant for {engagement_id}"},
        "description": {"short": "Discovery requirements assistant",
                        "full": "Chat about the requirements catalog and approve decisions for this engagement."},
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#00338D",
        "bots": [{
            "botId": bot_app_id,
            "scopes": ["team", "groupChat", "personal"],
            "supportsFiles": False,
            "isNotificationOnly": False,
        }],
        "permissions": ["identity", "messageTeamMembers"],
        # engagement binding the bot reads back on each turn
        "channelData": {"engagement_id": engagement_id},
    }
