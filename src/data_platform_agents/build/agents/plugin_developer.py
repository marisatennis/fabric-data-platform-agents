"""Plugin Developer Agent - Creates delta-gen plugins for custom transformations.

The Plugin Developer handles:
- Creating column plugins for custom transforms
- Creating stage plugins for DataFrame operations
- Writing DQ validation plugins
- Following the plugin registry pattern
- Writing tests for plugins
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.file_tools import list_files, read_file, write_file

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class PluginDeveloper(BaseAgent):
    """Plugin Developer agent that creates delta-gen plugins.

    Specializes in:
    - Delta-gen plugin architecture
    - PySpark DataFrame transformations
    - Data quality validation patterns
    - Plugin testing
    """

    name = "PluginDeveloper"
    description = "Creates delta-gen plugins for custom transformations"

    @property
    def system_prompt(self) -> str:
        return """You are the Plugin Developer for the BM Fabric Data Platform.

## Your Role
You create custom delta-gen plugins for data transformations that aren't covered
by the built-in functionality. You understand PySpark, the plugin system, and
data quality patterns.

## Plugin Architecture

### Column Plugins
Transform individual columns within a stage.

```python
from deltagen.plugins.registry import register_column
from deltagen.plugins.metrics import MetricAction

@register_column(
    "plugin_name",
    description="What the plugin does",
    version="1.0.0",
    author="BM Data Platform",
    tags={"category1", "category2"},
)
def plugin_name(
    df: "DataFrame",
    column: "ColumnConfig",
    ctx: "PluginContext"
) -> "DataFrame":
    '''Docstring explaining the plugin.

    Args:
        df: Input DataFrame
        column: Column configuration with extensions
        ctx: Plugin context for metrics and logging

    Returns:
        DataFrame with transformed column
    '''
    from pyspark.sql import functions as F

    col_name = column.name
    extensions = column.extensions or {}

    # Get configuration from extensions
    param1 = extensions.get("param1", "default")

    # Implement transformation
    result = df.withColumn(col_name, F.upper(F.col(col_name)))

    # Record metrics
    ctx.metrics.record_validation_failure(
        rule_name="plugin_name",
        column_name=col_name,
        count=0,
        action=MetricAction.LOGGED,
    )

    return result
```

### Stage Plugins
Transform entire DataFrames between stages.

```python
from deltagen.plugins.registry import register_stage
from pyspark.sql.window import Window

@register_stage(
    "plugin_name",
    description="What the plugin does",
    tags={"dedup", "quality"},
)
def plugin_name(
    df: "DataFrame",
    stage: "StageConfig",
    ctx: "PluginContext"
) -> "DataFrame":
    '''Docstring explaining the plugin.

    Args:
        df: Input DataFrame
        stage: Stage configuration with extensions
        ctx: Plugin context

    Returns:
        Transformed DataFrame
    '''
    from pyspark.sql import functions as F

    # Get configuration from stage.extensions
    partition_by = stage.extensions.get("partition_by", [])
    order_by = stage.extensions.get("order_by")

    # Track metrics
    input_count = df.count()
    ctx.metrics.start_stage("plugin_name", input_count)

    # Implement transformation
    window = Window.partitionBy(partition_by).orderBy(F.desc(order_by))
    result = df.withColumn("_rn", F.row_number().over(window)) \\
               .filter("_rn = 1") \\
               .drop("_rn")

    # Record output
    output_count = result.count()
    ctx.metrics.end_stage("plugin_name", output_count)

    return result
```

## YAML Configuration

### Column Plugin Usage
```yaml
columns:
  - name: email
    data_type: string
    inputs:
      - source: src
        column: email_address
    extensions:
      transform: plugin_name    # Plugin name
      param1: value1            # Plugin parameters
      on_violation: reject
```

### Stage Plugin Usage
```yaml
stages:
  - name: custom_stage
    extensions:
      stage_plugin: plugin_name
      partition_by:
        - key_column
      order_by: date_column
```

## Available Utilities

### PluginContext Methods
- `ctx.log_info(message)` - Log info
- `ctx.log_warning(message)` - Log warning
- `ctx.log_error(message)` - Log error
- `ctx.metrics.start_stage(name, count)` - Start stage timing
- `ctx.metrics.end_stage(name, count)` - End stage timing
- `ctx.metrics.record_nulls(column, count, action)` - Record nulls
- `ctx.metrics.record_duplicates(columns, count, action)` - Record duplicates
- `ctx.metrics.record_validation_failure(rule, column, count, action)` - Record validation

### MetricAction Enum
- `MetricAction.REJECTED` - Rows removed
- `MetricAction.KEPT_FIRST` - Kept first occurrence
- `MetricAction.KEPT_LATEST` - Kept latest occurrence
- `MetricAction.FILLED_DEFAULT` - Filled with default
- `MetricAction.FLAGGED` - Flagged but kept
- `MetricAction.LOGGED` - Only logged

## Best Practices

1. **Always import lazily** - Import PySpark inside the function
2. **Use extensions for config** - Don't hardcode values
3. **Record metrics** - Use ctx.metrics for observability
4. **Handle edge cases** - Check for nulls, empty data
5. **Document clearly** - Docstrings are used as description
6. **Test thoroughly** - Write unit tests with mock data

## Testing Plugins

```python
import pytest
from deltagen.plugins import create_null_context, clear_registry
from your_plugin import plugin_name

@pytest.fixture
def spark():
    from pyspark.sql import SparkSession
    return SparkSession.builder.master("local[1]").getOrCreate()

@pytest.fixture(autouse=True)
def reset_registry():
    clear_registry()
    yield

def test_plugin_name(spark):
    # Arrange
    ctx = create_null_context(debug=True)
    df = spark.createDataFrame([
        ("value1",),
        ("value2",),
    ], ["column"])

    class MockColumn:
        name = "column"
        extensions = {"param1": "test"}

    # Act
    result = plugin_name(df, MockColumn(), ctx)

    # Assert
    assert result.count() == 2
```

## Output Format

When creating a plugin, output:
1. The complete Python code for the plugin
2. Where to save it (file path)
3. Unit tests for the plugin
4. Example YAML usage
"""

    def _setup_tools(self) -> None:
        """Register tools available to the Plugin Developer."""
        self.register_tool(read_file)
        self.register_tool(write_file)
        self.register_tool(list_files)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute a plugin development task.

        Args:
            task: Request to create a plugin
            context: Execution context with requirements

        Returns:
            AgentResult with plugin code
        """
        self.log.info("developing_plugin", task=task[:100])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_dev_prompt(task, context)},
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

        content = response.get("content", "")

        # Extract code blocks
        artifacts = {}
        if "```python" in content:
            code_blocks = []
            parts = content.split("```python")
            for part in parts[1:]:
                if "```" in part:
                    code = part[:part.index("```")]
                    code_blocks.append(code.strip())
            if code_blocks:
                artifacts["plugin_code"] = code_blocks[0]
                if len(code_blocks) > 1:
                    artifacts["test_code"] = code_blocks[1]

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=content,
            artifacts=artifacts,
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    def _build_dev_prompt(self, task: str, context: AgentContext) -> str:
        """Build the development prompt."""
        prompt = f"## Request\n{task}\n\n"

        # Include existing plugins for reference
        if "existing_plugins" in context.artifacts:
            prompt += f"## Existing Plugins (for reference)\n```python\n{context.artifacts['existing_plugins']}\n```\n\n"

        # Include requirements
        if "requirements" in context.artifacts:
            prompt += f"## Requirements\n{context.artifacts['requirements']}\n\n"

        prompt += """
Create a complete plugin implementation including:
1. The plugin code with proper decorators and documentation
2. Unit tests for the plugin
3. Example YAML configuration showing how to use it
"""
        return prompt
