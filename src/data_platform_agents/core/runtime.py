"""Agent runtime - manages model connections and agent lifecycle."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import structlog
import yaml
from azure.ai.inference import ChatCompletionsClient
from azure.ai.inference.models import (
    AssistantMessage,
    ChatCompletionsToolDefinition,
    ChatRequestMessage,
    FunctionDefinition,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from azure.core.credentials import AzureKeyCredential
from azure.identity import DefaultAzureCredential

logger = structlog.get_logger()


class AgentRuntime:
    """Runtime environment for agents.

    Manages:
    - Azure AI model connections
    - Configuration loading
    - Agent lifecycle
    - Tool registration
    """

    def __init__(
        self,
        config_path: str | Path | None = None,
        endpoint: str | None = None,
        api_key: str | None = None,
    ):
        """Initialize the agent runtime.

        Args:
            config_path: Path to settings.yaml
            endpoint: Azure AI endpoint (or from env/config)
            api_key: API key for authentication (or from env)

        Authentication:
            - If AZURE_AI_API_KEY is set, uses API key authentication
            - Otherwise, uses DefaultAzureCredential (Azure AD)
        """
        self.config = self._load_config(config_path)
        self.endpoint = endpoint or os.environ.get("AZURE_AI_ENDPOINT")
        self.api_key = api_key or os.environ.get("AZURE_AI_API_KEY")

        # Use API key if provided, otherwise Azure AD
        if self.api_key:
            self.credential = AzureKeyCredential(self.api_key)
            self.log = logger.bind(component="runtime", auth="api_key")
        else:
            self.credential = DefaultAzureCredential()
            self.log = logger.bind(component="runtime", auth="azure_ad")

        self._clients: dict[str, ChatCompletionsClient] = {}

    def _load_config(self, config_path: str | Path | None) -> dict[str, Any]:
        """Load configuration from YAML file."""
        if config_path is None:
            # Default to config/settings.yaml relative to package
            config_path = Path(__file__).parent.parent.parent.parent / "config" / "settings.yaml"

        config_path = Path(config_path)
        if not config_path.exists():
            self.log.warning("config_not_found", path=str(config_path))
            return {}

        with open(config_path) as f:
            config = yaml.safe_load(f)

        # Expand environment variables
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
        """Get configuration for a specific agent.

        Args:
            agent_name: Name of the agent (lowercase)

        Returns:
            Agent configuration dict
        """
        agents = self.config.get("agents", {})
        return agents.get(agent_name, {})

    def get_client(self, model: str) -> ChatCompletionsClient:
        """Get or create a chat completions client for a model.

        Args:
            model: Model name (e.g., "gpt-4o")

        Returns:
            ChatCompletionsClient instance
        """
        if model not in self._clients:
            if not self.endpoint:
                raise ValueError(
                    "Azure AI endpoint not configured. "
                    "Set AZURE_AI_ENDPOINT environment variable."
                )

            self._clients[model] = ChatCompletionsClient(
                endpoint=self.endpoint,
                credential=self.credential,
            )
            self.log.info("created_client", model=model)

        return self._clients[model]

    async def call_model(
        self,
        messages: list[dict[str, Any]],
        model: str = "gpt-4o",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Call the model with messages and optional tools.

        Args:
            messages: List of message dicts with 'role' and 'content'
            model: Model deployment name in Azure AI Foundry
            temperature: Sampling temperature
            max_tokens: Maximum tokens in response
            tools: Tool definitions for function calling

        Returns:
            Model response as dict
        """
        client = self.get_client(model)

        # Convert messages to SDK format
        sdk_messages: list[ChatRequestMessage] = []
        for msg in messages:
            role = msg["role"]
            content = msg.get("content")

            if role == "system":
                sdk_messages.append(SystemMessage(content=content))
            elif role == "user":
                sdk_messages.append(UserMessage(content=content))
            elif role == "assistant":
                # Handle assistant messages with tool calls
                tool_calls = msg.get("tool_calls")
                if tool_calls:
                    sdk_messages.append(AssistantMessage(
                        content=content,
                        tool_calls=tool_calls,
                    ))
                else:
                    sdk_messages.append(AssistantMessage(content=content))
            elif role == "tool":
                # Handle tool response messages
                sdk_messages.append(ToolMessage(
                    content=content,
                    tool_call_id=msg.get("tool_call_id", ""),
                ))

        # Convert tools if provided
        sdk_tools = None
        if tools:
            sdk_tools = [
                ChatCompletionsToolDefinition(
                    function=FunctionDefinition(
                        name=t["function"]["name"],
                        description=t["function"]["description"],
                        parameters=t["function"]["parameters"],
                    )
                )
                for t in tools
            ]

        self.log.info(
            "calling_model",
            model=model,
            message_count=len(messages),
            has_tools=tools is not None,
        )

        # Call the model - model param is the deployment name
        response = client.complete(
            messages=sdk_messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=sdk_tools,
        )

        # Extract response content
        choice = response.choices[0]
        result = {
            "content": choice.message.content,
            "finish_reason": choice.finish_reason,
            "tool_calls": None,
            "usage": {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
                "total_tokens": response.usage.total_tokens,
            },
        }

        # Handle tool calls
        if choice.message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": tc.id,
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in choice.message.tool_calls
            ]

        return result

    def get_path(self, key: str) -> Path:
        """Get a configured path.

        Args:
            key: Path key from config (e.g., "mapping_files")

        Returns:
            Path object
        """
        paths = self.config.get("paths", {})
        return Path(paths.get(key, ""))

    def get_ado_config(self) -> dict[str, Any]:
        """Get Azure DevOps configuration."""
        return self.config.get("azure", {}).get("devops", {})

    def get_fabric_config(self) -> dict[str, Any]:
        """Get Microsoft Fabric configuration."""
        return self.config.get("azure", {}).get("fabric", {})
