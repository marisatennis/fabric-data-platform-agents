"""Config Generator Agent - Generates delta-gen YAML configurations.

The Config Generator handles:
- Transforming parsed mapping specs into YAML configs
- Applying layer-specific defaults
- Configuring policies (merge, SCD, incremental)
- Setting up stages correctly
- Handling variable substitution
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...modelling.schemas.mapping_spec import MappingSpec
from ..tools.mapping_compiler import (
    MappingCompilationError,
    assess_mapping,
    compile_mapping,
)
from ..tools.file_tools import validate_yaml

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class ConfigGenerator(BaseAgent):
    """Config Generator agent that creates delta-gen YAML configurations.

    Specializes in:
    - Delta-gen YAML structure and syntax
    - Policy configuration (merge, SCD types)
    - Stage setup (transformation, deduplication, DQ)
    - Column definitions with extensions
    """

    name = "ConfigGenerator"
    description = "Generates delta-gen YAML configurations"

    async def _call_model(
        self,
        messages: list[dict[str, str]],
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Generate repeatably for an identical mapping specification.

        Config generation is a build step, not a creative-writing task.  Force
        greedy decoding even when a deployment-wide agent setting specifies a
        non-zero temperature.  The runtime abstraction does not expose a
        provider-independent seed, so temperature zero is the deterministic
        mechanism used here.
        """
        config = self.runtime.get_agent_config(self.name.lower())
        return await self.runtime.call_model(
            messages=messages,
            model=config.get("model", "claude-sonnet-4-20250514"),
            temperature=0,
            max_tokens=config.get("max_tokens", 4096),
            tools=tools,
            agent=self.name,
        )

    @property
    def system_prompt(self) -> str:
        return """You are the Configuration Generator for the BM Fabric Data Platform.

## Your Role
You generate delta-gen YAML configuration files from parsed mapping specifications.
You understand the full YAML schema and know how to configure complex pipelines.

## Source addressing rules (hard requirements)
- GOLD tables never read the silver lakehouse directly — they read it through
  OneLake shortcut schemas in the gold lakehouse named `silver_<source_system>`.
  A mapping reference `silver.<source_system>.<entity>` MUST become
  `catalog: gold, schema: silver_<source_system>, table: <entity>`
  (e.g. `silver.store_master.store` → schema `silver_store_master`, table `store`).
  Never emit `schema: silver`.
- A date/calendar dimension with no physical source table is GENERATED:
  use `sources: [{name: src, generated: true}]` and build the calendar in the
  stage (no schema/table keys).

## YAML Configuration Structure

```yaml
name: table_name                 # Required: table identifier
layer: gold                      # Required: bronze, silver, or gold
target_schema: dimension         # Required: target schema (dimension, fact, etc.)
description: "Table description" # Required: human-readable description

# Policies control optimization and orchestration
policies:
  optimisation:
    load_mode: merge            # append, overwrite, merge
    merge_strategy: scd_type2   # update_all, update_changed, insert_only, scd_type2
    # SCD Type 2 specific
    effective_date_col: Valid_From
    end_date_col: Valid_To
    current_flag_col: Is_Current
    hash_columns:               # Columns to track for changes
      - AccountID
  creation:
    notebook_name: gold-template
  orchestration:
    batch: 1                    # Execution batch number
    order: 2                    # Order within batch
    active: true

# Incremental loading configuration
incremental:
  filter_mode: watermark
  source_watermark_column: last_modified_date
  watermark_column: LastModifiedDate

# Data quality configuration
dq:
  rejected_table: ${defaults.dq.rejected_table}
  duplicates_table: ${defaults.dq.duplicates_table}
  log_sample_size: ${defaults.dq.log_sample_size}

# Metadata extensions
extensions:
  design_mapping: design/mapping/gold/dimension/Table.MD
  source_system: salesforce

# Source table definitions
sources:
  - name: src                   # Alias used in expressions
    catalog: gold
    schema: silver_salesforce
    table: contact
  - name: account               # Join source
    catalog: gold
    schema: silver_salesforce
    table: account

# Processing stages (executed in order)
stages:
  # Stage 1: Main transformation
  - name: build_table
    mode: transformation
    joins:
      - name: account_join
        type: left
        source: account
        conditions:
          - left: src.account_id
            right: account.account_id
            operator: "="
    columns:
      - name: ColumnName
        data_type: string
        nullable: false
        default: ${defaults.columns.default_string}
        inputs:
          - source: src
            column: source_column
          # OR use expression
          - expression: "cast(src.field as string)"
        extensions:
          transform: not_null
          on_null: reject
        description: "Column description"

  # Stage 2: Deduplication
  - name: dedupe_records
    extensions:
      stage_plugin: dedupe_keep_last
      partition_by:
        - NaturalKey
      order_by: LastModifiedDate
      order_desc: true

  # Stage 3: Data quality check
  - name: check_dups
    extensions:
      stage_plugin: check_duplicates
      natural_keys:
        - NaturalKey
      on_duplicate: reject
```

## Key Configuration Patterns

### SCD Type 2 Configuration
```yaml
policies:
  optimisation:
    load_mode: merge
    merge_strategy: scd_type2
    effective_date_col: Valid_From
    end_date_col: Valid_To
    current_flag_col: Is_Current
    hash_columns:
      - AccountID  # Columns to track for changes

stages:
  - name: build_scd2_history
    columns:
      - name: Valid_From
        inputs:
          - expression: "LastModifiedDate"
      - name: Valid_To
        inputs:
          - expression: "LEAD(LastModifiedDate) OVER (PARTITION BY NaturalKey ORDER BY LastModifiedDate)"
      - name: Is_Current
        data_type: boolean
        inputs:
          - expression: "CASE WHEN LEAD(LastModifiedDate) OVER (...) IS NULL THEN true ELSE false END"
```

### Incremental with Deduplication
```yaml
incremental:
  filter_mode: watermark
  source_watermark_column: modified_date
  watermark_column: ModifiedDate

stages:
  - name: transform
    # ... column definitions ...

  - name: dedupe
    extensions:
      stage_plugin: dedupe_keep_last
      partition_by: [NaturalKey]
      order_by: ModifiedDate
      order_desc: true
```

### Column with DQ Validation
```yaml
columns:
  - name: Status
    data_type: string
    nullable: false
    default: "Unknown"
    inputs:
      - source: src
        column: status_code
    extensions:
      transform: in_set
      allowed_values: ["ACTIVE", "INACTIVE", "PENDING"]
      on_violation: reject
```

## Variable Substitution

Use `${...}` for defaults:
- `${defaults.columns.default_string}` → "Unknown"
- `${defaults.columns.default_date}` → "1900-01-01"
- `${defaults.dq.rejected_table}` → logging table
- `${defaults.dq.log_sample_size}` → 100

## Silver-Layer Shape (when layer == "silver")

Silver tables are simpler than gold and are routed by `source_system`. When the
mapping spec says `layer: silver`, generate YAML with:

- `target_schema: <source_system>` (e.g. `salesforce`, NOT `dimension`/`fact`)
- `extensions.source_system: <source_system>` — REQUIRED; must be one of
  `salesforce`, `sharepoint`, `adls`, `mapping`, `transform`
- `extensions.design_mapping: design/mapping/silver/<source_system>/<Name>.MD`
- `policies.creation.notebook_name: silver-template` (not `gold-template`)
- `policies.optimisation.merge_strategy: update_changed` by default
  (no SCD2 on silver — those columns live in gold)
- `sources[0].catalog: silver` and `sources[0].schema: bronze_<source_system>`
- Stage chain is typically `base` (transformation) → optional `dedupe` →
  optional `check_duplicates`. No `scd_history` stage.

Example silver shape (Salesforce account):
```yaml
name: account
layer: silver
target_schema: salesforce
extensions:
  design_mapping: design/mapping/silver/salesforce/account.MD
  source_system: salesforce
policies:
  creation:
    notebook_name: silver-template
  optimisation:
    load_mode: merge
    merge_strategy: update_changed
sources:
  - name: src
    catalog: silver
    schema: bronze_salesforce
    table: account
```

## Column Expression Rules (CRITICAL — these cause runtime PlanBuilderError if wrong)

The transformation stage projects directly from the SOURCE columns. The engine
resolves every expression against the SOURCE schema only — it CANNOT see other
target/output columns defined in the same stage.

1. Expressions MUST reference SOURCE columns (e.g. `src.account_id`), never the
   TARGET column names you are creating in the same stage.
2. If a mapping describes a derived column in terms of another TARGET column
   (e.g. "AccountID = hash(AccountNaturalID)"), you MUST resolve it back to the
   underlying SOURCE column. AccountNaturalID maps from `src.account_id`, so the
   surrogate key expression is `md5(src.account_id)` — NOT `md5(AccountNaturalID)`.
3. Surrogate keys: always use `md5` on the SOURCE natural-key column(s), e.g.
   `md5(src.account_id)`. Never use `uuid()` or another per-run random value.
4. Every bare column identifier in an expression must be a real source column.
   Before emitting, check each expression's column refs against the source
   table's columns from the mapping spec.

## Merge / SCD Rules

- If `merge_strategy: update_changed` (or any SCD strategy), you MUST add
  `hash_columns:` under `policies.optimisation` listing the columns used for
  change detection (typically the non-key business columns). Without it the
  engine errors at runtime.

## Validation Rules

Before outputting YAML:
1. All required fields are present
2. Data types are valid (string, integer, long, double, decimal, boolean, date, timestamp)
3. Stage order is correct (transform before dedupe before DQ)
4. Natural keys are marked correctly
5. Merge strategy matches SCD columns AND hash_columns is set when required
6. Every expression references SOURCE columns only (see Column Expression Rules)
7. Every dimension includes an `ensure_sentinels` stage whose
   `extensions.records` seeds an UNKNOWN member.  Set the dimension's surrogate
   key to the fixed value `UNKNOWN` and its natural key to `UNKNOWN`.  This row
   is the deterministic target for fact foreign-key fallbacks.

## Output Format

Output valid YAML that can be directly saved to a file.
Do NOT include markdown code blocks - output raw YAML only.
Ensure proper indentation (2 spaces).
"""

    def _setup_tools(self) -> None:
        """Keep generation a pure mapping-spec to YAML transformation.

        The workflow owns file persistence and validation. Giving this agent
        filesystem tools lets it ignore the supplied contract, create side
        files, or exhaust its tool loop without returning the YAML artifact.
        """

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute a YAML generation task.

        Args:
            task: Request to generate YAML config
            context: Execution context with mapping spec

        Returns:
            AgentResult with generated YAML
        """
        self.log.info("generating_config", task=task[:100])

        mapping_contract = context.artifacts.get("mapping_spec")
        if isinstance(mapping_contract, MappingSpec):
            assessment = assess_mapping(mapping_contract)
            try:
                yaml_content = compile_mapping(mapping_contract)
            except MappingCompilationError as exc:
                return AgentResult(
                    agent_name=self.name,
                    status=AgentStatus.FAILED,
                    error=f"Mapping assessment blocked compilation: {exc}",
                    artifacts={"mapping_assessment": exc.assessment},
                )
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.COMPLETED,
                output=yaml_content,
                artifacts={
                    "yaml_config": yaml_content,
                    "mapping_assessment": assessment,
                },
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_generate_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls
        max_iterations = 5
        iteration = 0
        while response.get("tool_calls") and iteration < max_iterations:
            iteration += 1
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])

                result = await self._execute_tool(tool_name, args)
                result_str = json.dumps(result) if isinstance(result, (dict, list)) else str(result)

                messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": result_str,
                })

            response = await self._call_model(messages, tools=tools)

        content = response.get("content")
        if not isinstance(content, str) or not content.strip():
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="Config generator returned no YAML content",
                output=content,
            )

        # Extract YAML from response (remove markdown if present)
        yaml_content = content
        if "```yaml" in content:
            start = content.index("```yaml") + 7
            end = content.index("```", start)
            yaml_content = content[start:end].strip()
        elif "```" in content:
            start = content.index("```") + 3
            end = content.index("```", start)
            yaml_content = content[start:end].strip()

        # Validate the YAML
        validation = validate_yaml(yaml_content)
        if not validation["valid"]:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"Generated invalid YAML: {validation['errors']}",
                output=yaml_content,
            )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=yaml_content,
            artifacts={"yaml_config": yaml_content},
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _build_generate_prompt(self, task: str, context: AgentContext) -> str:
        """Build the generation prompt."""
        prompt = f"## Request\n{task}\n\n"

        # Include mapping spec
        if "mapping_spec" in context.artifacts:
            spec = context.artifacts["mapping_spec"]
            prompt += f"## Mapping Specification\n```json\n{json.dumps(spec, indent=2)}\n```\n\n"

            # Surface explicit join keys so the join conditions are NOT inferred.
            # The mapping spec already carries `joins`, but call them out plainly
            # so the model uses the given keys verbatim (left/right) rather than
            # guessing a join key from the source columns.
            joins = spec.get("joins") if isinstance(spec, dict) else None
            if joins:
                prompt += "## Join keys (authoritative — use these EXACT conditions; do NOT infer join keys)\n"
                for j in joins:
                    prompt += (
                        f"- {j.get('name')}: {j.get('type', 'left')} join `{j.get('source')}` "
                        f"ON {j.get('left')} = {j.get('right')}\n"
                    )
                prompt += "\n"

        # Include defaults if available
        if "defaults" in context.artifacts:
            prompt += f"## Defaults Configuration\n```yaml\n{context.artifacts['defaults']}\n```\n\n"

        # Include example config if available
        if "example_config" in context.artifacts:
            prompt += f"## Example Configuration (for reference)\n```yaml\n{context.artifacts['example_config']}\n```\n\n"

        # Include architect review if available
        if "architect_review" in context.artifacts:
            prompt += f"## Architect Review Notes\n{context.artifacts['architect_review']}\n\n"

        prompt += """
Generate a complete delta-gen YAML configuration based on the mapping specification.
Follow all the patterns and rules in your system prompt.
Output ONLY the raw YAML content, without markdown code blocks.
"""
        return prompt

    async def generate_from_spec(
        self,
        mapping_spec: dict[str, Any],
        defaults_path: str | None = None,
        example_path: str | None = None,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Generate YAML from a mapping specification.

        Args:
            mapping_spec: Parsed mapping specification dict
            defaults_path: Path to defaults YAML (optional)
            example_path: Path to example config (optional)
            context: Execution context

        Returns:
            AgentResult with generated YAML
        """
        ctx = context or AgentContext(workflow_id="generate")
        ctx = ctx.with_artifact("mapping_spec", mapping_spec)

        # Load defaults
        if defaults_path:
            try:
                defaults = read_file(defaults_path)
                ctx = ctx.with_artifact("defaults", defaults)
            except FileNotFoundError:
                pass

        # Load example
        if example_path:
            try:
                example = read_file(example_path)
                ctx = ctx.with_artifact("example_config", example)
            except FileNotFoundError:
                pass

        table_name = mapping_spec.get("table_name", "unknown")
        task = f"Generate a delta-gen YAML configuration for table '{table_name}'"
        return await self.execute(task, ctx)
