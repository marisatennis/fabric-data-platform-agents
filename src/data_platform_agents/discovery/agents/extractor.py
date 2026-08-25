"""Discovery extraction sub-agent (ADO #55682).

High-recall, mandatory-citation extractor. Given ONE normalized artifact it
emits four streams — stated requirements, implied requirements, decisions,
open questions — and refuses to emit any item that doesn't resolve to a real
citation in that artifact.

The "guarded in code, not just in prompt" promise is kept by
:mod:`.extraction`: ``citation`` is a required field (structural), and
:func:`~.extraction.verify_citation` confirms the citation actually points at
something the artifact says (integrity). This agent wires the two together
and, per item, either keeps it, drops it with a reason, or — in ``strict``
mode — aborts.

Provider-agnostic: the model is whatever the runtime backend serves for the
``discoveryextractor`` agent config (gpt-4o / gpt-5.1 via Foundry in v1;
Anthropic-via-Foundry when that backend is switched on). Nothing here names a
provider.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..normalizers import NormalizedEmail, NormalizedTranscript
from ..schemas import QuestionnaireResponse, RequirementsCatalog
from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from .extraction import (
    ArtifactKind,
    DroppedItem,
    ExtractedDecision,
    ExtractedCatalogItem,
    ExtractedOpenQuestion,
    ExtractedRequirement,
    ExtractionResult,
    GuardViolation,
    NormalizedArtifact,
    verify_citation,
)

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime

PROMPT_VERSION = "discovery-extractor/v1"

# Default only — real selection comes from config/settings.yaml
# (agents.discoveryextractor.model). Kept low-temp for citation fidelity.
_DEFAULT_MODEL = "gpt-4o"
_TEMPERATURE = 0.1
# Typed structural candidates make the discovery response materially larger
# than the original four prose streams. Opus 4.7 consumed the old 8k ceiling
# on the Kingsway questionnaire and returned unterminated JSON (#58344).
_MAX_TOKENS = 16384


class DiscoveryExtractor(BaseAgent):
    """Extracts requirements / decisions / open questions from one artifact."""

    name = "DiscoveryExtractor"
    description = (
        "Reads one normalized discovery artifact (transcript/email/questionnaire) "
        "and emits cited requirements, decisions, and open questions."
    )

    @property
    def system_prompt(self) -> str:
        return """You are the Discovery Extraction agent for a Fabric data-platform engagement.

## Your job
Read ONE source artifact (a meeting transcript, an email, or a questionnaire
response) and pull out everything that matters for building the requirements
catalog. Favour RECALL: it is better to surface a borderline item than to miss
a real one — a human reviews everything you emit. But every item you emit MUST
be backed by a citation that points at the exact place in THIS artifact that
justifies it. No citation, no item. Never invent a quote, timestamp, question
id, or message id.

## Emit five streams
1. stated_requirements  — something the client explicitly asked for.
2. implied_requirements — something they did not say outright but that clearly
   follows. Each MUST include an `inference_rationale` saying why you inferred it.
3. decisions            — a choice that was actually made *within* this artifact
   (e.g. "we agreed to use the CRM as the source of truth"). Not choices you
   are making.
4. open_questions       — anything unresolved, contradictory, or needing a
   human answer. Set `blocking: true` if design can't proceed without it.
5. catalog_items        — concrete platform facts. Each entry has `section`
   (sources, data_quality_findings, silver_entities, facts, dimensions,
   metrics, or nfrs), a `payload` shaped like that requirements-catalog
   section, and its own citation. Do not turn a named source, grain, metric,
   quality issue or SLA into a generic user story. Use provisional valid IDs
   in payloads; the deterministic maintainer allocates the durable IDs. A
   metric payload must also carry `fact_name`, so it is nested under the right
   fact. Emit the fact before its metrics.

## Exact structural payload contract
Use these plural section names and fields. Never omit a required field; use
`{"name":"TBD","role":"..."}` for an unknown owner and `"TBD"` for an
unknown grain/target/remediation. Relationship fields may use the companion
`*_name` form when the durable catalogue ID is not known yet.
- sources: name; business_owner; technical_owner; data_owner; optional vendor,
  source_system, access_method, refresh_cadence, contains_pii,
  data_classification. `source_system` is an exact routing key only when the
  engagement manifest or artifact explicitly supplies it; never invent one.
  A source is the physical business system/platform (for example a POS, product
  master, store master or inventory platform), not one of its tables, files or
  feeds. Emit every explicitly named platform even when another system also
  carries a copy of the same entity. When multiple sales channels explicitly
  land in the same physical order store, emit one combined source rather than
  treating each channel as a separate platform.
- data_quality_findings: source_id OR source_name; issue; severity
  (low|medium|high|critical); owner; remediation.
- silver_entities: name; grain; data_owner; optional business_key, scd,
  dedup_rule, source_names (or sources IDs).
- facts: name beginning `f_`; grain; owner; optional
  source_silver_entity_names and conformed_dimensions. A fact is the measurable
  business event/snapshot implied by an explicit grain; emit it even when the
  speaker does not use the word "fact".
- dimensions: name beginning `d_`; grain; data_owner; optional scd and
  source_silver_entity_name.
- metrics: name; definition; metric_owner; fact_name (required).
- nfrs: category; requirement; target; owner.

Do not emit the same technical fact as a generic requirement as well. A named
source, key, grain, quality issue, dimension, measure or SLA belongs in
catalog_items. A business outcome or user need belongs in requirements.
When the artifact names both an order header and order-line source, emit both
silver grains. Every proposed dimension must have a corresponding silver entity
candidate when its source shape is evidenced. Prefer stable source-aligned
names (`pos_order`, `pos_order_line`, `product`, `store`, `customer`,
`stock_snapshot`, `stock_receipt`) over report-specific synonyms.
Only emit a gold fact when the client needs that measurable business event or
snapshot as an analytical output. A silver ingestion feed is not automatically
a separate gold fact.

## Citations (mandatory, one source location per item)
Each item carries a `citation` object whose `type` MUST match the artifact:
- transcript →  {"type":"transcript","sharepoint_url":"<given url>","timestamp":"HH:MM:SS.fff","quote":"<verbatim substring of ONE turn>"}
- email      →  {"type":"email","message_id":"<given message id>","quote":"<verbatim substring of the body or subject>"}
- questionnaire → {"type":"questionnaire","ref":"<the Q-id, e.g. Q4.7>"} (the id alone is the citation; no quote needed)

The `quote` must be copied verbatim from the artifact so it can be verified by
exact substring match. For transcripts, the `timestamp` must be the timestamp
of the SAME turn the quote comes from — cite one turn per item; if your
evidence spans two turns, emit two items.

## Output
Return ONLY a JSON object, no prose, with exactly these keys (use [] when empty):
{
  "stated_requirements":  [{"id":"REQ-1","text":"...","suggested_phase":null,"suggested_owner_role":null,"confidence":0.0,"citation":{...}}],
  "implied_requirements": [{"id":"IMP-1","text":"...","inference_rationale":"...","confidence":0.0,"citation":{...}}],
  "decisions":            [{"id":"DEC-1","summary":"...","options_considered":[],"chosen":null,"decided_by":null,"confidence":0.0,"citation":{...}}],
  "open_questions":       [{"id":"OQ-1","question":"...","blocking":false,"suggested_phase":null,"confidence":0.0,"citation":{...}}]
  ,"catalog_items":       [{"id":"CAT-1","section":"sources","payload":{"id":"S-001","name":"...","business_owner":{"name":"TBD","role":"business owner"},"technical_owner":{"name":"TBD","role":"technical owner"},"data_owner":{"name":"TBD","role":"data owner"}},"confidence":0.0,"citation":{...}}]
}
`confidence` is your own 0..1 estimate. `suggested_phase` is one of
use_case, data_custodians, sources_quality, design_refinement, or null.
"""

    def _setup_tools(self) -> None:
        # The extractor reasons over text handed to it in the prompt; it has
        # no tools and makes a single model call.
        return None

    # --------------------------------------------------------------- public API

    async def extract(
        self,
        artifact: NormalizedArtifact,
        *,
        engagement_id: str,
        artifact_ref: str,
        prompt_version: str = PROMPT_VERSION,
        strict: bool = False,
        catalog: RequirementsCatalog | None = None,
    ) -> ExtractionResult:
        """Extract from any supported normalized artifact.

        Args:
            artifact: a NormalizedTranscript, NormalizedEmail, or QuestionnaireResponse.
            engagement_id: the engagement this artifact belongs to (multi-tenant key).
            artifact_ref: the citation anchor — SharePoint URL for transcript/email,
                or the questionnaire filename. Transcript citations are checked
                against this exact URL.
            prompt_version: recorded on the result for reproducibility.
            strict: if True, any item that fails the citation guard raises
                GuardViolation instead of being moved to `dropped`.

        Returns:
            ExtractionResult with the four streams plus any dropped items.
        """
        kind, rendered = self._render(artifact, artifact_ref)
        if catalog is not None:
            live_stories = [
                story for story in catalog.user_stories
                if story.superseded_by is None
            ]
            rendered = "\n".join([
                "# CURRENT LIVE CATALOG (semantic context)",
                *(f"- {story.id}: {story.story}" for story in live_stories),
                "",
                "# SOURCE ARTIFACT",
                rendered,
            ])
        model = self.runtime.get_agent_config(self.name.lower()).get(
            "model", _DEFAULT_MODEL
        )

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": rendered},
        ]
        response = await self.runtime.call_model(
            messages=messages,
            model=model,
            temperature=_TEMPERATURE,
            max_tokens=_MAX_TOKENS,
            agent=self.name,
        )
        content = response.get("content") or ""
        raw = self._parse_json(content)
        # ``{}`` remains a valid explicit empty result. Prose, truncated JSON,
        # or an empty response ending at the token ceiling is a failed handoff.
        if not raw and (
            content.strip() not in ("", "{}")
            or response.get("finish_reason") == "max_tokens"
        ):
            reason = response.get("finish_reason") or "unknown"
            raise GuardViolation(
                "discovery extraction returned no parseable JSON "
                f"(finish_reason={reason}); refusing to treat a truncated or "
                "malformed model response as an empty artifact"
            )

        result = ExtractionResult(
            engagement_id=engagement_id,
            artifact_kind=kind,
            artifact_ref=artifact_ref,
            prompt_version=prompt_version,
            model=model,
        )
        self._collect(raw, artifact, artifact_ref, result)

        if strict and result.dropped:
            reasons = "; ".join(f"[{d.stream}] {d.reason}" for d in result.dropped)
            raise GuardViolation(
                f"strict extraction: {len(result.dropped)} item(s) failed the "
                f"citation guard: {reasons}"
            )
        return result

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry point. Expects the normalized artifact and its anchor
        in ``context.artifacts``:

            artifacts["artifact"]      -> NormalizedArtifact
            artifacts["artifact_ref"]  -> str (SharePoint URL / filename)
            context.metadata["engagement_id"] -> str
        """
        artifact = context.artifacts.get("artifact")
        artifact_ref = context.artifacts.get("artifact_ref")
        engagement_id = context.metadata.get("engagement_id") or context.ticket_id
        if artifact is None or not artifact_ref or not engagement_id:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=(
                    "DiscoveryExtractor requires context.artifacts['artifact'], "
                    "context.artifacts['artifact_ref'], and a context engagement_id"
                ),
            )
        try:
            result = await self.extract(
                artifact,
                engagement_id=engagement_id,
                artifact_ref=artifact_ref,
                strict=bool(context.metadata.get("strict", False)),
                catalog=context.artifacts.get("catalog"),
            )
        except GuardViolation as exc:
            return AgentResult(
                agent_name=self.name, status=AgentStatus.FAILED, error=str(exc)
            )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=result.model_dump(mode="json"),
            artifacts={"extraction_result": result},
        )

    # --------------------------------------------------------------- rendering

    def _render(
        self, artifact: NormalizedArtifact, artifact_ref: str
    ) -> tuple[ArtifactKind, str]:
        if isinstance(artifact, NormalizedTranscript):
            return "transcript", self._render_transcript(artifact, artifact_ref)
        if isinstance(artifact, NormalizedEmail):
            return "email", self._render_email(artifact)
        if isinstance(artifact, QuestionnaireResponse):
            return "questionnaire", self._render_questionnaire(artifact)
        raise TypeError(f"unsupported artifact type: {type(artifact).__name__}")

    @staticmethod
    def _render_transcript(t: NormalizedTranscript, artifact_ref: str) -> str:
        lines = [
            f"# Meeting transcript",
            f"sharepoint_url (cite this verbatim): {artifact_ref}",
            f"speakers: {', '.join(t.speakers) or 'unknown'}",
            "",
            "## Turns (cite a quote and the matching timestamp from a SINGLE turn)",
        ]
        for turn in t.turns:
            who = turn.speaker or "UNKNOWN"
            lines.append(f"[{turn.start}] {who}: {turn.text}")
        return "\n".join(lines)

    @staticmethod
    def _render_email(e: NormalizedEmail) -> str:
        return "\n".join(
            [
                "# Email",
                f"message_id (cite this verbatim): {e.message_id}",
                f"from: {e.from_address}",
                f"subject: {e.subject or '(none)'}",
                "",
                "## Body",
                e.body_text or "(empty plain-text body)",
            ]
        )

    @staticmethod
    def _render_questionnaire(q: QuestionnaireResponse) -> str:
        lines = [
            "# Intake questionnaire response",
            f"submitted_by: {q.submitted_by}",
            "",
            "## Answers (cite the Q-id)",
        ]
        for qid, answer in q.answers.items():
            lines.append(f"{qid}: {answer}")
        return "\n".join(lines)

    # --------------------------------------------------------------- parsing

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        """Pull the JSON object out of the model's reply.

        Tolerates ```json fences and leading/trailing prose by slicing from
        the first ``{`` to the last ``}``. Returns {} on any failure — an
        unparseable reply yields an empty extraction rather than an exception,
        which the caller can detect via ``emitted_count == 0``.
        """
        if not content:
            return {}
        try:
            start = content.index("{")
            end = content.rindex("}") + 1
        except ValueError:
            return {}
        try:
            parsed = json.loads(content[start:end])
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    # --------------------------------------------------------------- collection

    def _collect(
        self,
        raw: dict[str, Any],
        artifact: NormalizedArtifact,
        artifact_ref: str,
        result: ExtractionResult,
    ) -> None:
        self._collect_stream(
            raw.get("stated_requirements"),
            ExtractedRequirement,
            "stated",
            artifact,
            artifact_ref,
            result.stated_requirements,
            result,
        )
        self._collect_stream(
            raw.get("implied_requirements"),
            ExtractedRequirement,
            "implied",
            artifact,
            artifact_ref,
            result.implied_requirements,
            result,
            require_rationale=True,
        )
        self._collect_stream(
            raw.get("decisions"),
            ExtractedDecision,
            "decision",
            artifact,
            artifact_ref,
            result.decisions,
            result,
        )
        self._collect_stream(
            raw.get("open_questions"),
            ExtractedOpenQuestion,
            "open_question",
            artifact,
            artifact_ref,
            result.open_questions,
            result,
        )
        self._collect_stream(
            raw.get("catalog_items"), ExtractedCatalogItem, "catalog_item",
            artifact, artifact_ref, result.catalog_items, result,
        )

    def _collect_stream(
        self,
        items: Any,
        model_cls: type,
        stream: str,
        artifact: NormalizedArtifact,
        artifact_ref: str,
        sink: list,
        result: ExtractionResult,
        *,
        require_rationale: bool = False,
    ) -> None:
        if not isinstance(items, list):
            return
        for entry in items:
            if not isinstance(entry, dict):
                result.dropped.append(
                    DroppedItem(stream=stream, reason="item was not an object", raw={})
                )
                continue
            try:
                item = model_cls(**entry)
            except Exception as exc:  # pydantic ValidationError, etc.
                # Missing/invalid citation lands here — structural guard.
                result.dropped.append(
                    DroppedItem(
                        stream=stream,
                        reason=f"failed validation (likely missing/invalid citation): {exc}",
                        raw=entry,
                    )
                )
                continue

            if require_rationale and not (item.inference_rationale or "").strip():
                result.dropped.append(
                    DroppedItem(
                        stream=stream,
                        reason="implied requirement is missing an inference_rationale",
                        raw=entry,
                    )
                )
                continue

            reason = verify_citation(
                item.citation, artifact, artifact_ref=artifact_ref
            )
            if reason is not None:
                result.dropped.append(
                    DroppedItem(stream=stream, reason=reason, raw=entry)
                )
                continue

            sink.append(item)
