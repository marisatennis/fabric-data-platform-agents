"""Source discovery & schema-profiling sub-agent (#56411).

Connects (read-only) to an engagement source system, profiles its schema and
data, and folds the evidence back into the requirements catalog: it enriches
the Source item (§3, volume + PII) and mints DataQualityFinding items (§4) for
the issues profiling can prove. Hands the raw profile report to the modeller
and mapper via ``AgentResult.artifacts``.

The heavy lifting is deterministic (see :mod:`..profiling` and
:mod:`..findings`) — the profiling numbers are facts, not model output. The
agent is the workflow-facing wrapper implementing the :class:`BaseAgent`
contract.
"""

from __future__ import annotations

from typing import Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...discovery.schemas import DataQualityFinding, RequirementsCatalog, Source
from ..findings import (
    DEFAULT_NULL_RATE_THRESHOLD,
    derive_quality_findings,
    enrich_source,
)
from ..judgement import (
    DEFAULT_MODEL,
    MAX_TOKENS,
    NARRATION_SYSTEM_SUFFIX,
    TEMPERATURE,
    apply_narration,
    parse_narration,
    render_narration_prompt,
)
from ..profiling import SourceProfileReport, profile_source
from ..profiling.connectors import SourceConnector


class SourceProfiler(BaseAgent):
    """Profiles one source system and grounds the catalog in its real data."""

    name = "SourceProfiler"
    description = (
        "Connects read-only to an engagement source system, profiles schema and "
        "data (row counts, null rates, cardinality, candidate keys, PII signals, "
        "referential gaps), and writes cited evidence into the catalog's Source "
        "and Data-quality sections."
    )

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Source Profiling agent for a Fabric data-platform "
            "engagement. You are given deterministic profiling evidence about a "
            "source system — row counts, null rates, cardinality, candidate keys, "
            "PII signals, and referential gaps — and the approved requirements "
            "catalog. Your job is to ground the catalog's Source and "
            "Data-quality sections in what the data actually contains, never in "
            "guesses. Every data-quality finding must cite the observed evidence. "
            "You operate strictly read-only against source systems."
        )

    def _setup_tools(self) -> None:
        # Profiling runs through the read-only connector handed in via context,
        # not model-invoked tools. No tools to register.
        return None

    def profile_source_item(
        self,
        catalog: RequirementsCatalog,
        source_id: str,
        connector: SourceConnector,
        *,
        foreign_key_hints: list[Any] | None = None,
        related_connectors: Any | None = None,
        null_rate_threshold: float = DEFAULT_NULL_RATE_THRESHOLD,
    ) -> tuple[SourceProfileReport, Source, list[DataQualityFinding]]:
        """Profile ``source_id`` and derive its catalog updates.

        Returns the raw report, the enriched Source, and the new findings.
        Raises ``KeyError`` if ``source_id`` isn't in the catalog.

        ``related_connectors`` (the other source systems' read-only connectors)
        lets a foreign-key hint whose target table lives in *another* system be
        checked — the cross-source referential profiling of #58353.
        """
        source = next((s for s in catalog.sources if s.id == source_id), None)
        if source is None:
            raise KeyError(f"Source {source_id!r} not found in catalog")

        report = profile_source(
            connector,
            foreign_key_hints=foreign_key_hints,
            related_connectors=related_connectors,
        )
        enriched = enrich_source(source, report)
        findings = derive_quality_findings(
            report,
            source,
            existing_findings=catalog.data_quality_findings,
            null_rate_threshold=null_rate_threshold,
        )
        return report, enriched, findings

    async def narrate_findings(
        self,
        report: SourceProfileReport,
        findings: list[DataQualityFinding],
    ) -> list[DataQualityFinding]:
        """Refine finding prose with the model, preserving every structural field.

        Judgement overlay (opt-in): the model rewrites each finding's ``issue`` /
        ``remediation`` into clearer, business-facing prose grounded in the
        profiling evidence. Severity, source, id, and citations are code-enforced
        immutable (see :func:`..judgement.apply_narration`). Degrades to the
        deterministic findings on any model error or unparseable response — the
        narration is an enrichment, never a dependency.
        """
        if not findings:
            return findings
        config = self.runtime.get_agent_config(self.name.lower())
        messages = [
            {"role": "system", "content": self.system_prompt + NARRATION_SYSTEM_SUFFIX},
            {"role": "user", "content": render_narration_prompt(report, findings)},
        ]
        try:
            resp = await self.runtime.call_model(
                messages=messages,
                model=config.get("model", DEFAULT_MODEL),
                temperature=config.get("temperature", TEMPERATURE),
                max_tokens=config.get("max_tokens", MAX_TOKENS),
                agent=self.name,
            )
        except Exception as exc:  # noqa: BLE001 — judgement must never break profiling
            self.log.warning("narration_skipped", error=str(exc))
            return findings
        refined = parse_narration(resp.get("content") or "")
        narrated = apply_narration(findings, refined)
        self.log.info("findings_narrated", refined=len(refined), total=len(findings))
        return narrated

    @staticmethod
    def apply_to_catalog(
        catalog: RequirementsCatalog,
        enriched_source: Source,
        findings: list[DataQualityFinding],
    ) -> RequirementsCatalog:
        """Return a copy of ``catalog`` with the source swapped and findings added."""
        new_sources = [
            enriched_source if s.id == enriched_source.id else s
            for s in catalog.sources
        ]
        new_findings = [*catalog.data_quality_findings, *findings]
        return catalog.model_copy(
            update={"sources": new_sources, "data_quality_findings": new_findings}
        )

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry point.

        Expects in ``context.artifacts``: ``catalog`` (RequirementsCatalog),
        ``source_id`` (str), ``connector`` (SourceConnector). Optional:
        ``foreign_key_hints``, ``related_connectors`` (other sources' connectors,
        for cross-source referential checks — #58353). Optional
        ``context.metadata['null_rate_threshold']``.
        """
        catalog = context.artifacts.get("catalog")
        source_id = context.artifacts.get("source_id")
        connector = context.artifacts.get("connector")

        if (
            not isinstance(catalog, RequirementsCatalog)
            or not source_id
            or connector is None
        ):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=(
                    "SourceProfiler requires context.artifacts['catalog'] "
                    "(RequirementsCatalog), ['source_id'] (str), and "
                    "['connector'] (SourceConnector)."
                ),
            )

        try:
            report, enriched, findings = self.profile_source_item(
                catalog,
                source_id,
                connector,
                foreign_key_hints=context.artifacts.get("foreign_key_hints"),
                related_connectors=context.artifacts.get("related_connectors"),
                null_rate_threshold=context.metadata.get(
                    "null_rate_threshold", DEFAULT_NULL_RATE_THRESHOLD
                ),
            )
        except KeyError as exc:
            return AgentResult(
                agent_name=self.name, status=AgentStatus.FAILED, error=str(exc)
            )

        if context.metadata.get("narrate_findings"):
            findings = await self.narrate_findings(report, findings)

        updated_catalog = self.apply_to_catalog(catalog, enriched, findings)
        self.log.info(
            "source_profiled",
            source_id=source_id,
            tables=len(report.tables),
            findings=len(findings),
            pii=report.contains_pii,
        )

        output: dict[str, Any] = {
            "source_id": source_id,
            "tables_profiled": len(report.tables),
            "total_rows": report.total_rows,
            "pii_categories": report.pii_categories,
            "quality_findings": [f.model_dump(mode="json") for f in findings],
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={
                "profile_report": report,
                "enriched_source": enriched,
                "quality_findings": findings,
                "catalog": updated_catalog,
            },
        )
