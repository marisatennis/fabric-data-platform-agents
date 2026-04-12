"""Tool infrastructure for agents."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from functools import wraps
from typing import Any, Callable, ParamSpec, TypeVar

import structlog

logger = structlog.get_logger()

P = ParamSpec("P")
T = TypeVar("T")


class ToolStatus(Enum):
    """Status of a tool execution."""

    SUCCESS = "success"
    ERROR = "error"
    TIMEOUT = "timeout"
    PERMISSION_DENIED = "permission_denied"


@dataclass
class ToolResult:
    """Result from a tool execution."""

    tool_name: str
    status: ToolStatus
    output: Any = None
    error: str | None = None
    duration_ms: int = 0
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def success(self) -> bool:
        """Whether the tool execution was successful."""
        return self.status == ToolStatus.SUCCESS

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for model consumption."""
        if self.success:
            return {"result": self.output}
        return {"error": self.error or "Unknown error"}


@dataclass
class ToolParameter:
    """Definition of a tool parameter."""

    name: str
    type: str
    description: str
    required: bool = True
    enum: list[str] | None = None
    default: Any = None


class Tool:
    """A tool that agents can use to interact with external systems.

    Tools are the bridge between agents and the real world - they can
    read files, call APIs, execute code, etc.

    Tools are callable - calling them directly invokes the underlying function
    synchronously. Use execute() for async execution with result wrapping.
    """

    def __init__(
        self,
        name: str,
        description: str,
        func: Callable[..., Any],
        parameters: list[ToolParameter] | None = None,
    ):
        """Initialize a tool.

        Args:
            name: Unique name for the tool
            description: What the tool does (shown to the model)
            func: The function to execute
            parameters: Parameter definitions (auto-detected if not provided)
        """
        self.name = name
        self.description = description
        self.func = func
        self.parameters = parameters or self._extract_parameters(func)
        self.log = logger.bind(tool=name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Make Tool callable - invokes the underlying function directly.

        This allows tools to be used like regular functions:
            content = read_file(file_path)

        For async execution with result wrapping, use execute() instead.
        """
        return self.func(*args, **kwargs)

    def _extract_parameters(self, func: Callable) -> list[ToolParameter]:
        """Extract parameter definitions from function signature."""
        sig = inspect.signature(func)
        hints = getattr(func, "__annotations__", {})
        params = []

        for param_name, param in sig.parameters.items():
            if param_name in ("self", "cls"):
                continue

            # Determine type
            type_hint = hints.get(param_name, Any)
            type_str = self._type_to_json_schema_type(type_hint)

            # Check if required (no default)
            required = param.default is inspect.Parameter.empty
            default = None if required else param.default

            params.append(
                ToolParameter(
                    name=param_name,
                    type=type_str,
                    description=f"Parameter: {param_name}",
                    required=required,
                    default=default,
                )
            )

        return params

    def _type_to_json_schema_type(self, type_hint: Any) -> str:
        """Convert Python type hint to JSON Schema type."""
        type_mapping = {
            str: "string",
            int: "integer",
            float: "number",
            bool: "boolean",
            list: "array",
            dict: "object",
        }

        # Handle basic types
        if type_hint in type_mapping:
            return type_mapping[type_hint]

        # Handle Optional, Union, etc.
        origin = getattr(type_hint, "__origin__", None)
        if origin is list:
            return "array"
        if origin is dict:
            return "object"

        return "string"  # Default fallback

    def to_openai_schema(self) -> dict[str, Any]:
        """Convert to OpenAI function calling schema."""
        properties = {}
        required = []

        for param in self.parameters:
            prop = {"type": param.type, "description": param.description}
            if param.enum:
                prop["enum"] = param.enum
            properties[param.name] = prop

            if param.required:
                required.append(param.name)

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        }

    def to_claude_schema(self) -> dict[str, Any]:
        """Convert to Claude tool_use schema."""
        properties = {}
        required = []

        for param in self.parameters:
            prop: dict[str, Any] = {"type": param.type, "description": param.description}
            if param.enum:
                prop["enum"] = param.enum
            properties[param.name] = prop

            if param.required:
                required.append(param.name)

        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        }

    async def execute(self, **kwargs: Any) -> ToolResult:
        """Execute the tool with given arguments.

        Args:
            **kwargs: Arguments to pass to the tool function

        Returns:
            ToolResult with output or error
        """
        start_time = datetime.now(timezone.utc)
        self.log.info("executing", arguments=list(kwargs.keys()))

        try:
            # Handle both sync and async functions
            if asyncio.iscoroutinefunction(self.func):
                result = await self.func(**kwargs)
            else:
                result = self.func(**kwargs)

            duration = int((datetime.now(timezone.utc) - start_time).total_seconds() * 1000)

            self.log.info("completed", duration_ms=duration)
            return ToolResult(
                tool_name=self.name,
                status=ToolStatus.SUCCESS,
                output=result,
                duration_ms=duration,
            )

        except PermissionError as e:
            self.log.error("permission_denied", error=str(e))
            return ToolResult(
                tool_name=self.name,
                status=ToolStatus.PERMISSION_DENIED,
                error=str(e),
            )

        except TimeoutError as e:
            self.log.error("timeout", error=str(e))
            return ToolResult(
                tool_name=self.name,
                status=ToolStatus.TIMEOUT,
                error=str(e),
            )

        except Exception as e:
            self.log.error("error", error=str(e), exc_info=True)
            return ToolResult(
                tool_name=self.name,
                status=ToolStatus.ERROR,
                error=str(e),
            )


def tool(
    name: str | None = None,
    description: str | None = None,
    parameters: list[ToolParameter] | None = None,
) -> Callable[[Callable[P, T]], Tool]:
    """Decorator to convert a function into a Tool.

    Usage:
        @tool(name="read_file", description="Read contents of a file")
        def read_file(path: str) -> str:
            with open(path) as f:
                return f.read()
    """

    def decorator(func: Callable[P, T]) -> Tool:
        tool_name = name or func.__name__
        tool_description = description or func.__doc__ or f"Tool: {tool_name}"

        return Tool(
            name=tool_name,
            description=tool_description,
            func=func,
            parameters=parameters,
        )

    return decorator
