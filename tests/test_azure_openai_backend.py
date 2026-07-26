"""Azure OpenAI backend routing and transient-failure invariants."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from data_platform_agents.core.backends.azure_openai_backend import AzureOpenAIBackend


class FakeHTTPError(RuntimeError):
    """Small status-bearing exception for retry classification tests."""

    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _response(content: str = "ok"):
    message = SimpleNamespace(content=content, tool_calls=[])
    choice = SimpleNamespace(message=message, finish_reason="stop")
    usage = SimpleNamespace(prompt_tokens=2, completion_tokens=3, total_tokens=5)
    return SimpleNamespace(choices=[choice], usage=usage)


@pytest.fixture
def backend(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(
        "data_platform_agents.core.backends.azure_openai_backend.AzureOpenAI",
        MagicMock(return_value=client),
    )
    instance = AzureOpenAIBackend(
        endpoint="https://example.openai.azure.com",
        api_key="test-key",
        deployment="gpt-5.4-env",
    )
    instance._client = client
    return instance


async def _call(backend, *, model=None):
    return await backend.call_model(
        messages=[{"role": "user", "content": "hello"}],
        model=model,
    )


@pytest.mark.asyncio
async def test_configured_deployment_wins_over_legacy_agent_default(backend):
    """A hardcoded gpt-4o fallback must never silently downgrade an eval run."""
    backend._client.chat.completions.create.return_value = _response()

    result = await _call(backend, model="gpt-4o")

    sent = backend._client.chat.completions.create.call_args.kwargs
    assert sent["model"] == "gpt-5.4-env"
    assert result["resolved_model"] == "gpt-5.4-env"
    assert result["retry_count"] == 0
    assert result["degraded"] is False


@pytest.mark.asyncio
async def test_explicit_agent_pin_can_select_a_different_gpt_deployment(backend):
    """A non-default per-agent config pin remains a supported routing control."""
    backend._client.chat.completions.create.return_value = _response()

    result = await _call(backend, model="gpt-5.4-agent-pin")

    sent = backend._client.chat.completions.create.call_args.kwargs
    assert sent["model"] == "gpt-5.4-agent-pin"
    assert result["resolved_model"] == "gpt-5.4-agent-pin"


@pytest.mark.asyncio
async def test_non_gpt_model_hint_cannot_override_azure_deployment(backend):
    """Provider-mismatched hints must continue to route through Azure safely."""
    backend._client.chat.completions.create.return_value = _response()

    await _call(backend, model="claude-sonnet-4")

    assert backend._client.chat.completions.create.call_args.kwargs["model"] == "gpt-5.4-env"


@pytest.mark.asyncio
async def test_rate_limit_retries_with_bounded_backoff_and_marks_response_degraded(
    backend, monkeypatch
):
    """A recovered 429 must be visible rather than silently losing a stage."""
    backend._client.chat.completions.create.side_effect = [
        FakeHTTPError(429),
        FakeHTTPError(429),
        _response(),
    ]
    sleep = MagicMock()

    async def fake_sleep(delay):
        sleep(delay)

    monkeypatch.setattr(
        "data_platform_agents.core.backends.azure_openai_backend.asyncio.sleep",
        fake_sleep,
    )
    monkeypatch.setattr(
        "data_platform_agents.core.backends.azure_openai_backend.random.uniform",
        lambda _start, _end: 0.0,
    )

    result = await _call(backend)

    assert backend._client.chat.completions.create.call_count == 3
    assert [call.args[0] for call in sleep.call_args_list] == [1.0, 2.0]
    assert result["retry_count"] == 2
    assert result["degraded"] is True


@pytest.mark.asyncio
async def test_server_error_is_retried_but_bad_request_is_not(backend, monkeypatch):
    """Only transient status codes should consume retry attempts."""
    backend._client.chat.completions.create.side_effect = [
        FakeHTTPError(503),
        _response(),
    ]

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(
        "data_platform_agents.core.backends.azure_openai_backend.asyncio.sleep",
        no_sleep,
    )
    recovered = await _call(backend)
    assert recovered["retry_count"] == 1

    backend._client.chat.completions.create.reset_mock(side_effect=True)
    backend._client.chat.completions.create.side_effect = FakeHTTPError(400)
    with pytest.raises(FakeHTTPError, match="HTTP 400"):
        await _call(backend)
    assert backend._client.chat.completions.create.call_count == 1


@pytest.mark.asyncio
async def test_final_transient_failure_raises_after_fixed_attempt_bound(backend, monkeypatch):
    """Persistent outages must fail after four calls, never retry forever."""
    backend._client.chat.completions.create.side_effect = FakeHTTPError(500)
    sleep = MagicMock()

    async def fake_sleep(delay):
        sleep(delay)

    monkeypatch.setattr(
        "data_platform_agents.core.backends.azure_openai_backend.asyncio.sleep",
        fake_sleep,
    )
    monkeypatch.setattr(
        "data_platform_agents.core.backends.azure_openai_backend.random.uniform",
        lambda _start, _end: 0.0,
    )

    with pytest.raises(FakeHTTPError, match="HTTP 500"):
        await _call(backend)

    assert backend._client.chat.completions.create.call_count == 4
    assert [call.args[0] for call in sleep.call_args_list] == [1.0, 2.0, 4.0]
