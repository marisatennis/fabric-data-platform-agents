"""Adaptive Card builders for the discovery Teams bot (#55692).

Pure functions returning Adaptive Card payloads (plain dicts) — no Bot
Framework dependency, so they're fully unit-testable. The bot wraps these in
Bot Framework attachments at send time.
"""

from __future__ import annotations

from typing import Any

ADAPTIVE_CARD_CONTENT_TYPE = "application/vnd.microsoft.card.adaptive"
_SCHEMA = "http://adaptivecards.io/schemas/adaptive-card.json"


def _card(body: list[dict], actions: list[dict] | None = None) -> dict[str, Any]:
    card: dict[str, Any] = {
        "type": "AdaptiveCard", "version": "1.4", "$schema": _SCHEMA, "body": body,
    }
    if actions:
        card["actions"] = actions
    return card


def info_card(title: str, text: str) -> dict[str, Any]:
    return _card([
        {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
        {"type": "TextBlock", "text": text, "wrap": True},
    ])


def approval_request_card(decision_id: str, title: str, summary: str = "") -> dict[str, Any]:
    """A decision-approval card. The Approve/Reject buttons are Action.Submit
    so the click comes back as a message activity with ``value`` = the data
    below — which the bot turns into first-class TeamsCardEvidence."""
    body = [
        {"type": "TextBlock", "text": "Decision approval requested",
         "weight": "Bolder", "size": "Medium", "wrap": True},
        {"type": "FactSet", "facts": [{"title": "Decision", "value": decision_id}]},
        {"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True},
    ]
    if summary:
        body.append({"type": "TextBlock", "text": summary, "wrap": True, "isSubtle": True})
    body.append({"type": "TextBlock",
                 "text": "Clicking Approve records your sign-off as approval evidence on this ADR.",
                 "wrap": True, "isSubtle": True, "size": "Small"})
    actions = [
        {"type": "Action.Submit", "title": "Approve",
         "data": {"action": "approve", "decision_id": decision_id, "card_prompt": title}},
        {"type": "Action.Submit", "title": "Reject",
         "data": {"action": "reject", "decision_id": decision_id, "card_prompt": title}},
    ]
    return _card(body, actions)


def as_attachment(card: dict[str, Any]) -> dict[str, Any]:
    """Wrap an Adaptive Card as a Bot Framework attachment."""
    return {"contentType": ADAPTIVE_CARD_CONTENT_TYPE, "content": card}
