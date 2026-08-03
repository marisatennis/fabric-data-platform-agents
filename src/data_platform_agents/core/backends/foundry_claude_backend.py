"""Anthropic Claude through Azure AI Foundry using Azure AD authentication."""

from __future__ import annotations

import os

import structlog
from anthropic import AnthropicFoundry
from azure.identity import DefaultAzureCredential

from .anthropic_backend import AnthropicBackend

logger = structlog.get_logger()
DEFAULT_MODEL = "claude-opus-4-7"


class FoundryClaudeBackend(AnthropicBackend):
    """Reuse Claude message normalization against an Azure Foundry deployment."""

    name = "foundry_claude"
    include_temperature = False

    def __init__(
        self,
        resource: str | None = None,
        default_model: str | None = None,
        credential: DefaultAzureCredential | None = None,
    ):
        self.resource = resource or os.environ.get("AZURE_AI_FOUNDRY_RESOURCE")
        if not self.resource:
            raise ValueError(
                "FoundryClaudeBackend requires AZURE_AI_FOUNDRY_RESOURCE"
            )
        self.credential = credential or DefaultAzureCredential()

        def token_provider() -> str:
            return self.credential.get_token(
                "https://cognitiveservices.azure.com/.default"
            ).token

        self._client = AnthropicFoundry(
            resource=self.resource,
            azure_ad_token_provider=token_provider,
        )
        self.api_key = None
        self.default_model = default_model or os.environ.get(
            "ANTHROPIC_DEFAULT_MODEL", DEFAULT_MODEL
        )
        self.log = logger.bind(component="backend", provider=self.name)
