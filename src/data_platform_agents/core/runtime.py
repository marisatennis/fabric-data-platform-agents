"""Agent runtime - manages model connections and agent lifecycle."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import structlog
import yaml
from anthropic import Anthropic

logger = structlog.get_logger()


class AgentRuntime:
    """Runtime environment for agents.

    Manages:
    - Anthropic Claude model connections
    - Configuration loading
    - Agent lifecycle
    - Tool registration
    """

    def __init__(
        self,
        config_path: str | Path | None = None,
        api_key: str | None = None,
    ):
        """Initialize the agent runtime.

        Args:
            config_path: Path to settings.yaml
            api_key: Anthropic API key (or from env ANTHROPIC_API_KEY)
        """
        self.config = self._load_config(config_path)
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")

        if not self.api_key:
            raise ValueError(
                "Anthropic API key not configured. "
                "Set ANTHROPIC_API_KEY environment variable."
            )

        self._client = Anthropic(api_key=self.api_key)
        self.log = logger.bind(component="runtime", provider="anthropic")

    def _load_config(self, config_path: str | Path | None) -> dict[str, Any]:
        """Load configuration from YAML file."""
        if config_path is None:
            config_path = Path(__file__).parent.parent.parent.parent / "config" / "settings.yaml"

        config_path = Path(config_path)
        if not config_path.exists():
            self.log = logger.bind(component="runtime")
            self.log.warning("config_not_found", path=str(config_path))
            return {}

        with open(config_path) as f:
            config = yaml.safe_load(f)

        return self._expand_env_vars(config)

    def _expand_env_vars(self, obj: Any) -> Any:
        """Recursively expand ${VAR} environment variables in config."""
        if isinstance(obj, str):
            if obj.startswith("${") and obj.endswith("}"):
                var_name = obj[2:-1]
                return os.environ.get(var_name, obj)
            return obj
        elif isinstance(obj, dict):
            return {k: self._expand_env_vars(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._expand_env_vars(item) for item in obj]
        return obj

    def get_agent_config(self, agent_name: str) -> dict[str, Any]:
        """Get configuration for a specific agent."""
        agents = self.config.get("agents", {})
        return agents.get(agent_name, {})

    async def call_model(
        self,
        messages: list[dict[str, Any]],
        model: str = "claude-sonnet-4-20250514",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Call Claude with messages and optional tools.

        Args:
            messages: List of message dicts with 'role' and 'content'
            model: Claude model ID
            temperature: Sampling temperature
            max_tokens: Maximum tokens in response
            tools: Tool definitions in Claude format

        Returns:
            Normalized response dict with content, tool_calls, usage
        """
        # Separate system message from conversation messages
        system_prompt = None
        claude_messages = []

        for msg in messages:
            role = msg["role"]
            content = msg.get("content")

            if role == "system":
                system_prompt = content
            elif role == "user":
                claude_messages.append({"role": "user", "content": content})
            elif role == "assistant":
                # Handle assistant messages with tool use
                tool_calls = msg.get("tool_calls")
                if tool_calls:
                    # Convert to Claude's tool_use content blocks
                    content_blocks = []
                    if content:
                        content_blocks.append({"type": "text", "text": content})
                    for tc in tool_calls:
                        args = tc["function"]["arguments"]
                        if isinstance(args, str):
                            args = json.loads(args)
                        content_blocks.append({
                            "type": "tool_use",
                            "id": tc["id"],
                            "name": tc["function"]["name"],
                            "input": args,
                        })
                    claude_messages.append({"role": "assistant", "content": content_blocks})
                else:
                    claude_messages.append({"role": "assistant", "content": content or ""})
            elif role == "tool":
                # Convert tool results to Claude's tool_result format
                claude_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": msg.get("tool_call_id", ""),
                            "content": content or "",
                        }
                    ],
                })

        self.log.info(
            "calling_model",
            model=model,
            message_count=len(claude_messages),
            has_tools=tools is not None,
        )

        # Build API call kwargs
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": claude_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if system_prompt:
            kwargs["system"] = system_prompt
        if tools:
            kwargs["tools"] = tools

        # Call Claude
        response = self._client.messages.create(**kwargs)

        # Normalize response to internal format
        result: dict[str, Any] = {
            "content": None,
            "finish_reason": response.stop_reason,
            "tool_calls": None,
            "usage": {
                "prompt_tokens": response.usage.input_tokens,
                "completion_tokens": response.usage.output_tokens,
                "total_tokens": response.usage.input_tokens + response.usage.output_tokens,
            },
        }

        # Extract text content and tool calls from content blocks
        text_parts = []
        tool_calls = []

        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append({
                    "id": block.id,
                    "function": {
                        "name": block.name,
                        "arguments": json.dumps(block.input),
                    },
                })

        result["content"] = "\n".join(text_parts) if text_parts else None

        if tool_calls:
            result["tool_calls"] = tool_calls

        return result

    def get_path(self, key: str) -> Path:
        """Get a configured path."""
        paths = self.config.get("paths", {})
        return Path(paths.get(key, ""))

    def get_ado_config(self) -> dict[str, Any]:
        """Get Azure DevOps configuration."""
        return self.config.get("azure", {}).get("devops", {})

    def get_fabric_config(self) -> dict[str, Any]:
        """Get Microsoft Fabric configuration."""
        return self.config.get("azure", {}).get("fabric", {})
