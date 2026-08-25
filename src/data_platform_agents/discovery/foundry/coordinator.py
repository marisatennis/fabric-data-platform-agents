"""Discovery Foundry coordinator (#55687).

Top-level Foundry agent registered in the demo-ai-resource project (uksouth),
same hybrid pattern as the build coordinator: Foundry hosts the coordinator
agent and owns thread state + audit; its tool bodies run the local Python
discovery pipeline and return structured summaries. This module is a thin
Foundry-shaped wrapper, not a re-implementation.

High-level tools exposed to the Foundry agent:
  - run_discovery_intake(engagement_id, artifact_url, kind)
  - close_phase(engagement_id, phase)
  - capture_approval(engagement_id, decision_id, evidence)
  - chat_about_catalog(engagement_id, question)

Every tool carries an explicit ``engagement_id`` (multi-tenancy — no shared
state across engagements; each resolves its own engagement repo). Sub-agent
model selection goes through :class:`DiscoveryModelPolicy` (the model-swap
layer), so pointing an agent at a different model / Anthropic-via-Foundry is a
config change, not a code change.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable

import structlog

from ...core.runtime import AgentRuntime
from ..agents import ApprovalCapture
from ..agents.gap_analyst import detect_gaps
from ..guards import GuardViolation, PhaseTransitionPolicy
from ..normalizers import email as email_norm
from ..normalizers import transcript as transcript_norm
from ..repo import EngagementRepo
from ..schemas import Phase
from ..workflows import DiscoveryIntakeWorkflow
from .model_swap import DiscoveryModelPolicy

logger = structlog.get_logger()

#: (url) -> (raw_bytes_or_text, kind). Pluggable so the SharePoint fetch is
#: separate infra; tests and the workflow inject a concrete fetcher.
ArtifactFetcher = Callable[[str], tuple[str | bytes, str]]


# =============================================================================
# Foundry tool definitions (OpenAI function-tool shape)
# =============================================================================


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


def build_tool_defs() -> list[dict[str, Any]]:
    eng = {"type": "string", "description": "Engagement ID (multi-tenant key)."}
    return [
        _tool("run_discovery_intake",
              "Ingest one artifact (transcript/email/questionnaire) for an engagement and run "
              "the full discovery pipeline: normalize, extract cited items, find contradictions, "
              "update the requirements catalog, draft decisions, and produce a gap agenda. "
              "Returns a structured run summary.",
              {"engagement_id": eng,
               "artifact_url": {"type": "string", "description": "SharePoint URL of the artifact."},
               "kind": {"type": "string", "enum": ["transcript", "email", "questionnaire"]}},
              ["engagement_id", "artifact_url", "kind"]),
        _tool("close_phase",
              "Close the named discovery phase for an engagement and advance to the next. "
              "Reports any remaining gaps in the closed phase as sign-off blockers.",
              {"engagement_id": eng,
               "phase": {"type": "string",
                         "enum": ["use_case", "data_custodians", "sources_quality", "design_refinement"]}},
              ["engagement_id", "phase"]),
        _tool("capture_approval",
              "Capture verified approval evidence for a decision from an email reply or a meeting "
              "transcript, and transition the ADR to approved when a real approver is present.",
              {"engagement_id": eng,
               "decision_id": {"type": "string", "description": "ADR id, e.g. D-0001."},
               "evidence": {"type": "object", "description":
                            "{kind: 'email'|'meeting', raw: <eml text or vtt text>, "
                            "meeting_id?, sharepoint_url?}"}},
              ["engagement_id", "decision_id", "evidence"]),
        _tool("chat_about_catalog",
              "Answer a question about the engagement's current requirements catalog, grounded "
              "only in what the catalog records (use cases, stories, decisions, open questions).",
              {"engagement_id": eng,
               "question": {"type": "string"}},
              ["engagement_id", "question"]),
    ]


_INSTRUCTIONS = """\
You are the discovery coordinator for Fabric data-platform engagements. You do
NOT analyse transcripts, write requirements, or judge approvals yourself — the
local discovery sub-agents do that. Your job is to pick the right tool for the
request and pass the engagement_id through on every call.

- A new transcript/email/questionnaire landed -> run_discovery_intake.
- A consultant says a phase is signed off -> close_phase.
- An approval email/meeting arrived for a decision -> capture_approval.
- A question about the current state of requirements -> chat_about_catalog.

Summarise each tool's structured result back to the consultant in plain English,
including any contradictions surfaced, sign-off blockers, or items needing an owner.
"""


# =============================================================================
# Coordinator
# =============================================================================


@dataclass
class DiscoveryFoundryConfig:
    project_endpoint: str          # AZURE_AI_PROJECT_ENDPOINT
    model_deployment: str          # AZURE_AI_MODEL_DEPLOYMENT (gpt-4o / gpt-5.1)
    engagements_root: str          # base dir holding per-engagement repos
    agent_name: str = "discovery-coordinator"

    @classmethod
    def from_env(cls) -> "DiscoveryFoundryConfig":
        return cls(
            project_endpoint=os.environ["AZURE_AI_PROJECT_ENDPOINT"],
            model_deployment=os.environ.get("AZURE_AI_MODEL_DEPLOYMENT", "gpt-4o"),
            engagements_root=os.environ.get("DISCOVERY_ENGAGEMENTS_ROOT", ""),
            agent_name=os.environ.get("DISCOVERY_FOUNDRY_AGENT_NAME", "discovery-coordinator"),
        )


class DiscoveryFoundryCoordinator:
    """Foundry-shaped wrapper around the local discovery pipeline."""

    def __init__(
        self,
        config: DiscoveryFoundryConfig | None = None,
        *,
        runtime: AgentRuntime | None = None,
        model_policy: DiscoveryModelPolicy | None = None,
        artifact_fetcher: ArtifactFetcher | None = None,
    ) -> None:
        self.config = config or DiscoveryFoundryConfig.from_env()
        self.log = logger.bind(component="discovery_foundry_coordinator")
        self._runtime = runtime or AgentRuntime()
        # Model-swap layer: rebind get_agent_config so every sub-agent resolves
        # its model through the policy, no call-site changes.
        self.model_policy = model_policy or DiscoveryModelPolicy(
            default_model=self.config.model_deployment)
        self.model_policy.install(self._runtime)
        self._artifact_fetcher = artifact_fetcher
        self._project = None
        self._agent_id: str | None = None

    # ---- engagement repo resolution (multi-tenancy) --------------------

    def repo_for(self, engagement_id: str) -> EngagementRepo:
        if not self.config.engagements_root:
            raise ValueError("engagements_root not configured")
        # engagement_id is a path segment — refuse traversal.
        if "/" in engagement_id or ".." in engagement_id:
            raise ValueError(f"invalid engagement_id: {engagement_id!r}")
        return EngagementRepo(Path(self.config.engagements_root) / engagement_id)

    # ---- tool dispatch (unit-testable without Foundry) -----------------

    async def handle_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Route a Foundry tool call to its local body. Pure dispatch — this is
        the seam the Foundry run loop calls and tests exercise directly."""
        try:
            if name == "run_discovery_intake":
                return await self._run_discovery_intake(args)
            if name == "close_phase":
                return self._close_phase(args)
            if name == "capture_approval":
                return await self._capture_approval(args)
            if name == "chat_about_catalog":
                return await self._chat_about_catalog(args)
            return {"error": f"unknown tool: {name}"}
        except Exception as exc:  # tool bodies never crash the Foundry run
            self.log.warning("tool_failed", tool=name, error=str(exc))
            return {"error": f"{type(exc).__name__}: {exc}"}

    async def _run_discovery_intake(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._artifact_fetcher is None:
            return {"error": "no artifact_fetcher configured (SharePoint fetch is separate infra)"}
        raw, _kind = self._artifact_fetcher(args["artifact_url"])
        kind = args["kind"]
        repo = self.repo_for(args["engagement_id"])
        wf = DiscoveryIntakeWorkflow(self._runtime)
        summary = await wf.run(
            raw=raw, kind=kind, repo=repo, engagement_id=args["engagement_id"],
            artifact_ref=args["artifact_url"], today=date.today())
        return summary.model_dump(mode="json")

    def _close_phase(self, args: dict[str, Any]) -> dict[str, Any]:
        repo = self.repo_for(args["engagement_id"])
        catalog = repo.read_catalog()
        current: Phase = catalog.frontmatter.phase
        to_close: Phase = args["phase"]
        if to_close != current:
            return {"error": f"can only close the current phase ({current}), not {to_close!r}"}
        order = PhaseTransitionPolicy.ORDER
        idx = order.index(current)
        if idx + 1 >= len(order):
            return {"error": f"phase {current} is terminal; nothing to advance to"}
        nxt = order[idx + 1]
        PhaseTransitionPolicy().check(from_phase=current, to_phase=nxt)  # validates forward-by-one
        blockers = [g.model_dump(mode="json") for g in detect_gaps(catalog, current)
                    if g.severity in ("high", "critical")]
        catalog.frontmatter.phase = nxt
        repo.write_catalog(catalog, writer=self.config.agent_name,
                           prompt_version="discovery-foundry/v1", model="(deterministic)",
                           input_hashes=["close-phase"], note=f"close {current} -> {nxt}")
        return {"closed": current, "now": nxt, "signoff_blockers": blockers}

    async def _capture_approval(self, args: dict[str, Any]) -> dict[str, Any]:
        repo = self.repo_for(args["engagement_id"])
        ev = args["evidence"]
        agent = ApprovalCapture(self._runtime)
        if ev.get("kind") == "email":
            email = email_norm.parse(ev["raw"].encode("utf-8") if isinstance(ev["raw"], str) else ev["raw"])
            res = await agent.capture_from_email(email, repo=repo, decision_id=args["decision_id"],
                                                 today=date.today(),
                                                 eml_evidence_ref=ev.get("sharepoint_url"))
        elif ev.get("kind") == "meeting":
            tr = transcript_norm.parse(ev["raw"], source_path=ev.get("sharepoint_url", "<inline>"))
            res = await agent.capture_from_meeting(tr, repo=repo, decision_id=args["decision_id"],
                                                   today=date.today(),
                                                   meeting_id=ev.get("meeting_id", "unknown"),
                                                   sharepoint_url=ev.get("sharepoint_url"))
        else:
            return {"error": f"unknown evidence kind: {ev.get('kind')!r}"}
        return res.model_dump(mode="json")

    async def _chat_about_catalog(self, args: dict[str, Any]) -> dict[str, Any]:
        repo = self.repo_for(args["engagement_id"])
        catalog = repo.read_catalog()
        grounding = self._catalog_grounding(catalog)
        model = self.model_policy.resolve("discoveryconversational")
        messages = [
            {"role": "system", "content":
             "Answer the question using ONLY the catalog content provided. If the catalog does "
             "not contain the answer, say so plainly — do not speculate. Cite item IDs you rely on."},
            {"role": "user", "content": f"CATALOG:\n{grounding}\n\nQUESTION: {args['question']}"},
        ]
        resp = await self._runtime.call_model(messages=messages, model=model,
                                             temperature=0.0, max_tokens=1024)
        return {"answer": resp.get("content") or "", "grounded_on": len(grounding)}

    @staticmethod
    def _catalog_grounding(catalog) -> str:
        lines = []
        for uc in catalog.use_cases:
            lines.append(f"{uc.id} use-case: {uc.title} (sponsor {uc.sponsor.name})")
        for s in catalog.user_stories:
            if s.superseded_by is None:
                lines.append(f"{s.id} story [{s.status}] owner {s.owner.name}: {s.story}")
        for d in catalog.decision_log_index:
            lines.append(f"{d.id} decision [{d.status}]: {d.title}")
        for q in catalog.open_questions:
            if q.status == "open":
                lines.append(f"{q.id} open-question: {q.question}")
        return "\n".join(lines) or "(empty catalog)"

    # ---- Foundry lifecycle (lazy azure import; deploy-time) ------------

    def _ensure_project(self):
        if self._project is not None:
            return self._project
        from azure.ai.projects import AIProjectClient
        from azure.identity import DefaultAzureCredential
        self._project = AIProjectClient(
            endpoint=self.config.project_endpoint, credential=DefaultAzureCredential())
        return self._project

    def register_agent(self) -> str:
        """Create the Foundry agent if missing; return its ID. Idempotent."""
        project = self._ensure_project()
        for a in project.agents.list_agents():
            if a.name == self.config.agent_name:
                self._agent_id = a.id
                return a.id
        created = project.agents.create_agent(
            model=self.config.model_deployment, name=self.config.agent_name,
            instructions=_INSTRUCTIONS, tools=build_tool_defs())
        self._agent_id = created.id
        self.log.info("discovery_agent_created", agent_id=created.id)
        return created.id

    async def dispatch(self, prompt: str) -> dict[str, Any]:
        """Open a Foundry thread, send ``prompt``, run to completion, handling
        tool calls in-process via :meth:`handle_tool_call`."""
        project = self._ensure_project()
        if not self._agent_id:
            self.register_agent()
        thread = project.agents.create_thread()
        project.agents.create_message(thread_id=thread.id, role="user", content=prompt)
        run = project.agents.create_run(thread_id=thread.id, agent_id=self._agent_id)
        while True:
            run = project.agents.get_run(thread_id=thread.id, run_id=run.id)
            if run.status == "requires_action":
                outputs = []
                for call in run.required_action.submit_tool_outputs.tool_calls:
                    result = await self.handle_tool_call(
                        call.function.name, json.loads(call.function.arguments))
                    outputs.append({"tool_call_id": call.id, "output": json.dumps(result)})
                project.agents.submit_tool_outputs_to_run(
                    thread_id=thread.id, run_id=run.id, tool_outputs=outputs)
                continue
            if run.status in ("completed", "failed", "cancelled", "expired"):
                break
            await asyncio.sleep(2)
        messages = list(project.agents.list_messages(thread_id=thread.id).data)
        final = next((m for m in messages if m.role == "assistant"), None)
        return {"status": run.status, "thread_id": thread.id,
                "summary": (final.content[0].text.value if final and final.content else "")}
