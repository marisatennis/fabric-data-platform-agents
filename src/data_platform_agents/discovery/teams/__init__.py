"""Discovery Teams bot (#55692) — Azure Bot Service surface over the Foundry
coordinator. Free-text → conversational agent; adaptive cards → decision approvals.
"""

from __future__ import annotations

from .bot import DiscoveryTeamsBot, build_manifest
from .cards import approval_request_card, as_attachment, info_card

__all__ = [
    "DiscoveryTeamsBot",
    "build_manifest",
    "approval_request_card",
    "info_card",
    "as_attachment",
]
