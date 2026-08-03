"""Conceptual & logical modeller (#56412)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...core.base_agent import AgentResult, AgentStatus


class Modeller:
    """Adapter for the deterministic modelling core.

    The internal branch supplies the concrete core.  Keeping the adapter here
    makes its augmented catalogue an explicit stage artifact rather than
    forcing downstream orchestration to reconstruct it.
    """

    def __init__(self, core: Callable[[Any], Any] | None = None) -> None:
        self.core = core

    def run(self, catalogue: Any) -> Any:
        if self.core is None:
            raise NotImplementedError("Modeller is ticketed under #56412, not yet built.")
        return self.core(catalogue)

    async def execute(self, catalogue: Any) -> AgentResult:
        """Return the augmented catalogue as the canonical modelling artifact."""

        try:
            augmented = self.run(catalogue)
        except (TypeError, ValueError, NotImplementedError) as exc:
            return AgentResult(
                agent_name="Modeller",
                status=AgentStatus.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
        return AgentResult(
            agent_name="Modeller",
            status=AgentStatus.COMPLETED,
            output=augmented,
            artifacts={"augmented_catalogue": augmented},
        )
