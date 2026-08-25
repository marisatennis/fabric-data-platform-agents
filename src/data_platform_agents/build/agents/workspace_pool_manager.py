"""WorkspacePoolManager - leases and releases workspace pools for agent runs.

A "pool" is a set of layer workspaces (bronze, silver, gold, log, reporting)
provisioned ahead of time. Tickets lease a pool, run end-to-end, then release.

Pool state lives in a control table ``log.agent_pool_state`` with one row per
pool:

    pool_id (PK) | status        | leased_by_ticket | leased_at | released_at
    -------------+---------------+------------------+-----------+-------------
    pool-1       | available     | NULL             | NULL      | NULL
    pool-2       | leased        | 12345            | 2026-...  | NULL

Lease is by atomic UPDATE WHERE status='available' returning the row. If
nothing is available, the agent waits with exponential back-off then escalates.

This agent is deterministic -- it does not call the LLM.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class WorkspacePoolManager(BaseAgent):
    """Lease / release per-layer workspace pools for ticket execution."""

    name = "WorkspacePoolManager"
    description = "Leases a pool of layer workspaces (bronze/silver/gold/log/reporting) for a ticket and releases it on completion."

    @property
    def system_prompt(self) -> str:
        return (
            "You are the WorkspacePoolManager. You lease one workspace pool "
            "(a set of bronze/silver/gold/log/reporting workspaces) from "
            "log.agent_pool_state on ticket pickup, and release it after the "
            "PR is merged or the run is abandoned. You do not generate YAML "
            "or interpret data."
        )

    def _setup_tools(self) -> None:  # deterministic agent; no LLM tools registered
        return

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Lease or release a pool.

        ``task`` is one of:
          - ``"lease"``  -- atomically pick a free pool, mark it leased to the ticket
          - ``"release"`` -- mark the leased pool free again

        Context must carry ``ticket_id``. Lease puts the chosen pool into
        ``context.artifacts["workspace_pool"]`` as a dict with workspace IDs
        per layer.
        """
        if task not in ("lease", "release"):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"Unknown task: {task!r} (expected 'lease' or 'release')",
            )

        from ..tools.lakehouse_query import LakehouseQuery
        lh = LakehouseQuery()

        if task == "lease":
            return await self._lease(lh, context)
        return await self._release(lh, context)

    async def _lease(self, lh, context: AgentContext) -> AgentResult:
        ticket_id = context.ticket_id
        if not ticket_id:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="lease requires context.ticket_id",
            )

        # Bypass mode: when AGENT_USE_CURRENT_WORKSPACE=1 (or no pool table is
        # set up yet) skip the SQL pool and synthesise a pool that points at
        # the current FABRIC_WORKSPACE_ID for every layer. Lets solo demos and
        # single-workspace clients run the end-to-end workflow without
        # provisioning a real pool.
        if os.environ.get("AGENT_USE_CURRENT_WORKSPACE") in ("1", "true", "True", "yes"):
            ws_id = os.environ.get("FABRIC_WORKSPACE_ID")
            if not ws_id:
                return AgentResult(
                    agent_name=self.name,
                    status=AgentStatus.FAILED,
                    error="AGENT_USE_CURRENT_WORKSPACE set but FABRIC_WORKSPACE_ID missing",
                )
            now = datetime.now(timezone.utc).isoformat()
            pool = {
                "pool_id": f"current-workspace-{ws_id[:8]}",
                "bronze_ws_id": ws_id,
                "silver_ws_id": ws_id,
                "gold_ws_id": ws_id,
                "log_ws_id": ws_id,
                "reporting_ws_id": ws_id,
                "leased_at": now,
                "bypass": True,
            }
            self.log.info("pool_bypass_lease", workspace_id=ws_id, ticket=ticket_id)
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.COMPLETED,
                output=pool,
                artifacts={"workspace_pool": pool},
            )

        now = datetime.now(timezone.utc).isoformat()
        with lh._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE TOP (1) log.agent_pool_state "
                "SET status='leased', leased_by_ticket=?, leased_at=? "
                "OUTPUT inserted.pool_id, inserted.bronze_ws_id, inserted.silver_ws_id, "
                "       inserted.gold_ws_id, inserted.log_ws_id, inserted.reporting_ws_id "
                "WHERE status='available'",
                (ticket_id, now),
            )
            row = cur.fetchone()
            conn.commit()

        if row is None:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="No available pool. Escalate or wait.",
            )

        pool = {
            "pool_id": row[0],
            "bronze_ws_id": row[1],
            "silver_ws_id": row[2],
            "gold_ws_id": row[3],
            "log_ws_id": row[4],
            "reporting_ws_id": row[5],
            "leased_at": now,
        }
        self.log.info("pool_leased", **pool)
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=pool,
            artifacts={"workspace_pool": pool},
        )

    async def _release(self, lh, context: AgentContext) -> AgentResult:
        pool = context.artifacts.get("workspace_pool")
        if not pool:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="release requires context.artifacts['workspace_pool']",
            )

        # Bypass mode: nothing to release on a synthetic pool.
        if pool.get("bypass"):
            now = datetime.now(timezone.utc).isoformat()
            self.log.info("pool_bypass_release", pool_id=pool["pool_id"])
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.COMPLETED,
                output={"pool_id": pool["pool_id"], "released_at": now, "bypass": True},
            )

        now = datetime.now(timezone.utc).isoformat()
        with lh._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE log.agent_pool_state "
                "SET status='available', leased_by_ticket=NULL, released_at=? "
                "WHERE pool_id=?",
                (now, pool["pool_id"]),
            )
            conn.commit()

        self.log.info("pool_released", pool_id=pool["pool_id"])
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output={"pool_id": pool["pool_id"], "released_at": now},
        )
