"""Query a published Fabric data agent — the runtime side of the testing layer.

A published Fabric data agent exposes a single-tool **MCP server** at

    https://api.fabric.microsoft.com/v1/mcp/workspaces/{ws}/dataagents/{id}/agent

You send it a natural-language question and it answers from the lakehouse /
warehouse / semantic model it is grounded on. This module wraps that endpoint.

Design: the whole testing layer (acceptance + diagnosis) depends only on the
tiny :class:`DataAgentClient` protocol — ``ask(question) -> DataAgentAnswer``.
The live implementation (:class:`FabricDataAgentClient`) talks MCP; every test
injects a fake client instead, so the harness is exercised with zero live
calls. The MCP SDK and Azure credential libraries are imported lazily inside
the live path, so this module imports (and the harness tests run) without them
— matching the repo convention of keeping live deps out of CI.

This is a **non-deterministic** signal by nature — an LLM answers. It never
replaces the deterministic gates; it is the extra layer that asks the
business's own question and checks the answer. Treat a single answer as
evidence, not proof: the acceptance harness tolerates variance and can retry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

#: Fabric's MCP endpoint template for a published data agent.
MCP_URL_TEMPLATE = (
    "https://api.fabric.microsoft.com/v1/mcp/workspaces/{workspace_id}"
    "/dataagents/{data_agent_id}/agent"
)
#: Scope the bearer token must carry to call the endpoint.
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
#: MCP protocol version Fabric's DataAgent server speaks (verified live).
_PROTOCOL = "2025-06-18"


def _rpc(rpc_id: int, method: str, params: dict | None = None) -> dict:
    """A JSON-RPC 2.0 request envelope."""
    msg = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _parse(response) -> dict | None:
    """Parse a response body that may be JSON or an SSE (text/event-stream)
    frame — Fabric's MCP server returns either depending on the call."""
    import json as _json

    if "text/event-stream" in response.headers.get("content-type", ""):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return _json.loads(line[5:].strip())
        return None
    return response.json()


@dataclass
class DataAgentAnswer:
    """One answer from a data agent.

    ``text`` is the natural-language reply the harness parses. ``query`` is the
    generated SQL/DAX when the agent surfaces it (useful for diagnosis and for
    auditing *how* it answered); ``raw`` keeps the full tool payload so nothing
    is lost. ``error`` is set instead of ``text`` when the call failed.
    """

    text: str = ""
    query: str | None = None
    raw: Any = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def mcp_url(workspace_id: str, data_agent_id: str) -> str:
    """Build the MCP endpoint URL for a published data agent."""
    return MCP_URL_TEMPLATE.format(workspace_id=workspace_id,
                                   data_agent_id=data_agent_id)


@runtime_checkable
class DataAgentClient(Protocol):
    """The only surface the testing layer depends on — trivially fakeable."""

    async def ask(self, question: str) -> DataAgentAnswer:
        ...


@dataclass
class FabricDataAgentClient:
    """Live client: queries a published agent over its MCP endpoint.

    Auth is a bearer token for :data:`FABRIC_SCOPE`. Pass a ``token`` directly,
    or leave it None to resolve one from ``azure.identity`` at call time
    (``az login`` / a service principal). The ``mcp`` and ``azure-identity``
    packages are imported only here, only when a live call is made.
    """

    workspace_id: str
    data_agent_id: str
    token: str | None = None
    timeout: float = 90.0
    _credential: Any = field(default=None, repr=False)

    @property
    def url(self) -> str:
        return mcp_url(self.workspace_id, self.data_agent_id)

    def _bearer(self) -> str:
        if self.token:
            return self.token
        if self._credential is None:
            from azure.identity import AzureCliCredential  # lazy

            self._credential = AzureCliCredential()
        return self._credential.get_token(FABRIC_SCOPE).token

    async def ask(self, question: str) -> DataAgentAnswer:
        """Send one question to the agent and return its answer.

        Speaks the MCP streamable-HTTP JSON-RPC protocol directly over httpx —
        NOT the `mcp` Python SDK. The SDK's streamable_http client fails against
        Fabric's server ("Session terminated"); the raw protocol works and was
        verified live against a published agent. Fabric's DataAgent MCP server
        is stateless (returns no mcp-session-id), so we don't thread one.

        Any failure (auth, transport, tool error) is captured on the answer's
        ``error`` rather than raised, so one failed metric never aborts a whole
        acceptance run.
        """
        try:
            import httpx  # lazy — live only
        except ImportError as exc:  # pragma: no cover - env-dependent
            return DataAgentAnswer(error=f"httpx not installed: {exc}")

        headers = {
            "Authorization": f"Bearer {self._bearer()}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as c:
                init = await c.post(self.url, headers=headers, json=_rpc(
                    1, "initialize", {
                        "protocolVersion": _PROTOCOL, "capabilities": {},
                        "clientInfo": {"name": "dp-acceptance", "version": "1"}}))
                init.raise_for_status()
                sid = init.headers.get("mcp-session-id")
                if sid:
                    headers["mcp-session-id"] = sid
                await c.post(self.url, headers=headers,
                             json={"jsonrpc": "2.0", "method": "notifications/initialized"})

                listed = _parse(await c.post(self.url, headers=headers,
                                             json=_rpc(2, "tools/list")))
                tools = (listed or {}).get("result", {}).get("tools", [])
                if not tools:
                    return DataAgentAnswer(error="agent exposes no tools (published?)")
                tool = tools[0]
                arg = next(iter(tool["inputSchema"]["properties"]))

                called = _parse(await c.post(self.url, headers=headers, json=_rpc(
                    3, "tools/call", {"name": tool["name"], "arguments": {arg: question}})))
                if "error" in (called or {}):
                    return DataAgentAnswer(error=str(called["error"]), raw=called)
                content = (called or {}).get("result", {}).get("content", [])
                text = "\n".join(b.get("text", "") for b in content
                                 if b.get("type") == "text")
                return DataAgentAnswer(text=text, raw=called)
        except Exception as exc:  # pragma: no cover - live path
            return DataAgentAnswer(error=f"{type(exc).__name__}: {exc}")
