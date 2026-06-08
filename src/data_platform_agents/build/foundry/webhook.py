"""FastAPI ADO webhook entry-point.

Receives Azure DevOps service hook events (work-item updated) and dispatches
the ticket to the Foundry coordinator. This is the production trigger that
replaces the local CLI for routine new-table requests.

Local run::

    uvicorn data_platform_agents.build.foundry.webhook:app --host 0.0.0.0 --port 8080

Production deployment: see docs/FOUNDRY_DEPLOYMENT.md.
"""

from __future__ import annotations

import os
from typing import Any

import structlog

logger = structlog.get_logger()


def _lazy_app():
    """Build the FastAPI app lazily so importing the module doesn't require
    fastapi to be installed for callers that only want the coordinator."""
    try:
        from fastapi import FastAPI, HTTPException, Request
    except ImportError as e:
        raise RuntimeError(
            "fastapi is required for the webhook entry-point. "
            "Install with: pip install -e '.[foundry]'"
        ) from e

    from .coordinator import FoundryCoordinator

    app = FastAPI(title="Data Platform Agents — ADO webhook")
    coordinator = FoundryCoordinator()

    @app.on_event("startup")
    async def _on_startup() -> None:
        coordinator.register_agent()

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/ado-webhook")
    async def ado_webhook(request: Request) -> dict[str, Any]:
        # ADO sends JSON; verify the shared secret if configured.
        secret = os.environ.get("ADO_WEBHOOK_SECRET")
        if secret:
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Basic ") or auth.split(" ", 1)[1] != secret:
                raise HTTPException(status_code=401, detail="unauthorized")

        payload = await request.json()
        event_type = payload.get("eventType", "")
        resource = payload.get("resource", {})
        work_item_id = (
            resource.get("id")
            or resource.get("workItemId")
            or (resource.get("fields", {}).get("System.Id"))
        )
        if not work_item_id:
            raise HTTPException(status_code=400, detail="no work item id in payload")

        logger.info("ado_webhook_received", event_type=event_type, work_item_id=work_item_id)

        # Build the prompt the coordinator agent sees. We do NOT pre-parse the
        # ticket here -- that's the coordinator's job. We just hand it the
        # facts and let it decide whether to launch the workflow.
        prompt = (
            f"Azure DevOps event: {event_type}\n"
            f"Work item id: {work_item_id}\n"
            f"Resource summary: {resource.get('fields', {}).get('System.Title', '')!r}\n"
            "\n"
            "Decide whether to launch the end-to-end workflow for this ticket. "
            "If launching, infer table_name and layer from the ticket and call "
            "run_end_to_end_workflow. If not launching, explain why."
        )

        outcome = await coordinator.dispatch_ticket(
            ticket_id=str(work_item_id), prompt=prompt
        )
        return outcome

    return app


app = _lazy_app() if os.environ.get("DP_AGENTS_WEBHOOK_AUTOSTART", "1") == "1" else None
