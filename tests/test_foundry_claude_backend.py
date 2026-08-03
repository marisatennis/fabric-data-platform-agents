from unittest.mock import MagicMock, patch

from data_platform_agents.core.backends import FoundryClaudeBackend, get_backend


def test_foundry_backend_uses_aad_token_provider(monkeypatch):
    monkeypatch.setenv("AZURE_AI_FOUNDRY_RESOURCE", "example-resource")
    credential = MagicMock()
    credential.get_token.return_value.token = "token"

    with patch(
        "data_platform_agents.core.backends.foundry_claude_backend.AnthropicFoundry"
    ) as client:
        backend = FoundryClaudeBackend(credential=credential)
        provider = client.call_args.kwargs["azure_ad_token_provider"]

    assert backend.default_model == "claude-opus-4-7"
    assert provider() == "token"
    credential.get_token.assert_called_once_with(
        "https://cognitiveservices.azure.com/.default"
    )


def test_factory_selects_foundry_claude(monkeypatch):
    monkeypatch.setenv("AZURE_AI_FOUNDRY_RESOURCE", "example-resource")
    with patch(
        "data_platform_agents.core.backends.foundry_claude_backend.AnthropicFoundry"
    ):
        assert isinstance(get_backend("foundry_claude"), FoundryClaudeBackend)
