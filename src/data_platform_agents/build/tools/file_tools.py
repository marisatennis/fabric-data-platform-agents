"""File operation tools for reading, writing, and parsing files.

This module provides tools for agents to interact with the file system:
- Read/write files in the data platform repository
- Parse markdown mapping files
- Validate YAML configurations
- List files by pattern
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import structlog
import yaml

from ...core.tools import tool

logger = structlog.get_logger()


@tool(
    name="read_file",
    description="""Read the contents of a file.
    Returns the file content as text.
    Use for reading mapping files, YAML configs, or Python code.""",
)
def read_file(file_path: str) -> str:
    """Read file contents."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    return path.read_text()


@tool(
    name="write_file",
    description="""Write content to a file.
    Creates parent directories if they don't exist.
    Use for creating YAML configs or plugin code.""",
)
def write_file(file_path: str, content: str) -> dict[str, str]:
    """Write content to a file."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    logger.info("file_written", path=file_path, size=len(content))
    return {"status": "success", "path": str(path.absolute()), "size": len(content)}


@tool(
    name="list_files",
    description="""List files matching a glob pattern.
    Examples:
    - '*.yaml' - YAML files in current directory
    - '**/*.md' - All markdown files recursively
    - 'design/mapping/**/*.MD' - Mapping files
    Returns list of file paths.""",
)
def list_files(pattern: str, root_path: str | None = None) -> list[str]:
    """List files matching a pattern."""
    root = Path(root_path) if root_path else Path.cwd()
    matches = list(root.glob(pattern))
    return [str(p) for p in sorted(matches)]


@tool(
    name="validate_yaml",
    description="""Validate a YAML file for syntax errors.
    Returns validation result with any errors found.
    Use to check generated YAML before saving.""",
)
def validate_yaml(yaml_content: str) -> dict[str, Any]:
    """Validate YAML syntax."""
    try:
        data = yaml.safe_load(yaml_content)
        return {
            "valid": True,
            "errors": [],
            "keys": list(data.keys()) if isinstance(data, dict) else [],
        }
    except yaml.YAMLError as e:
        return {"valid": False, "errors": [str(e)], "keys": []}


@tool(
    name="parse_mapping_file",
    description="""Parse a markdown mapping file into structured data.
    Extracts:
    - Table name and layer
    - Source tables
    - Field mappings (source → target)
    - Data types and defaults
    - Natural keys
    - Load mode (incremental/full)
    Returns structured specification for YAML generation.""",
)
def parse_mapping_file(file_path: str) -> dict[str, Any]:
    """Parse a mapping markdown file into structured data."""
    content = read_file(file_path)
    return _parse_mapping_content(content, file_path)


def _parse_mapping_content(content: str, file_path: str) -> dict[str, Any]:
    """Parse mapping file content into structured specification.

    Handles the markdown table format used in design/mapping/ files.
    """
    result: dict[str, Any] = {
        "file_path": file_path,
        "table_name": "",
        "layer": "",
        "source_system": "",
        "description": "",
        "load_mode": "full",
        "watermark_column": None,
        "sources": [],
        "joins": [],
        "fields": [],
        "natural_keys": [],
        "errors": [],
    }

    # Extract layer and table name from file path
    path = Path(file_path)
    parts = path.parts

    # Try to find layer (silver, gold) in path; if silver, the next path
    # component is conventionally the source_system (salesforce|sharepoint|...).
    lower_parts = [p.lower() for p in parts]
    for i, part in enumerate(lower_parts):
        if part in ("silver", "gold", "bronze"):
            result["layer"] = part
            if part == "silver" and i + 1 < len(lower_parts) - 1:
                # next component is the source_system subdir
                result["source_system"] = lower_parts[i + 1]
            break

    # Fallback: derive layer from a "## <layer> layer table" heading in the doc
    # body when the path doesn't reveal it (common for ad-hoc mapping files).
    if not result["layer"]:
        layer_heading = re.search(
            r"^#+\s*(silver|gold|bronze)\s+layer\s+table",
            content,
            re.IGNORECASE | re.MULTILINE,
        )
        if layer_heading:
            result["layer"] = layer_heading.group(1).lower()

    # Header-based source_system override for silver (e.g. heading
    # "### silver.salesforce.account"). Anchored to a heading line so
    # non-heading mentions (e.g. a gold doc citing a silver source-table) don't
    # match. Only applied when layer is silver or absent — never overrides a
    # detected gold/bronze layer.
    if result["layer"] in ("silver", "") and not result["source_system"]:
        header_ss = re.search(
            r"^#+\s*silver\.([a-z][a-z0-9_]*)\.[a-z][a-z0-9_]*",
            content,
            re.IGNORECASE | re.MULTILINE,
        )
        if header_ss:
            result["source_system"] = header_ss.group(1).lower()
            if not result["layer"]:
                result["layer"] = "silver"

    # Table name from filename (remove .MD extension)
    result["table_name"] = path.stem.lower()

    # Parse document title/description
    title_match = re.search(r"#\s*Document Title:\s*\[([^\]]+)\]", content)
    if title_match:
        result["description"] = title_match.group(1)

    # Parse load mode
    if "incremental" in content.lower():
        result["load_mode"] = "incremental"
        # Try to find watermark column
        watermark_match = re.search(
            r"incremental.*?\[([^\]]+)\]", content, re.IGNORECASE
        )
        if watermark_match:
            result["watermark_column"] = watermark_match.group(1).strip("_")

    # Parse markdown tables
    # Look for lines that look like table rows: | col1 | col2 | ...
    table_lines = []
    in_table = False
    header_found = False

    for line in content.split("\n"):
        line = line.strip()
        if line.startswith("|") and line.endswith("|"):
            if not in_table:
                in_table = True
                table_lines = []
            table_lines.append(line)
        elif in_table and line.startswith("|"):
            table_lines.append(line)
        elif in_table and not line.startswith("|") and "---" not in line:
            # Process collected table
            if len(table_lines) > 1:
                _parse_mapping_table(table_lines, result)
            table_lines = []
            in_table = False

    # Process final table if any
    if table_lines and len(table_lines) > 1:
        _parse_mapping_table(table_lines, result)

    return result


def _parse_mapping_table(lines: list[str], result: dict[str, Any]) -> None:
    """Parse a markdown table into field mappings."""
    if not lines:
        return

    # Parse header
    header_line = lines[0]
    headers = [h.strip().lower() for h in header_line.split("|")[1:-1]]

    # Skip separator line (----)
    data_lines = [l for l in lines[1:] if "---" not in l]

    # Dispatch by table kind so a doc's Sources / Joins reference tables are
    # captured as structure (alias, schema, join keys) instead of being flattened
    # into the field list or dropped. Join keys MUST be captured deterministically
    # here — otherwise the downstream LLM ConfigGenerator infers them and gets
    # them wrong (the f_aum_snapshot region/product joins resolved on adviser_ref).
    hset = set(headers)
    if "condition" in hset or "join name" in hset:
        _parse_joins_table(headers, data_lines, result)
        return
    if "alias" in hset and "target field" not in hset and "gold field" not in hset:
        _parse_sources_table(headers, data_lines, result)
        return

    # Map common header variations
    header_map = {
        "source fields": "source_field",
        "source field": "source_field",
        "source_fields": "source_field",
        "target field": "target_field",
        "target_field": "target_field",
        "gold field": "target_field",
        "data type": "data_type",
        "datatype": "data_type",
        "data_type": "data_type",
        "isnull?": "nullable",
        "isnull": "nullable",
        "nullable": "nullable",
        "defaultvalue": "default",
        "default value": "default",
        "default": "default",
        "natural key": "natural_key",
        "natural_key": "natural_key",
        "source table": "source_table",
        "source system": "source_system",
        "notes": "notes",
        "etl stage": "etl_stage",
        "partition field": "partition_field",
    }

    normalized_headers = [header_map.get(h, h) for h in headers]

    # Find column indices
    def find_idx(name: str) -> int | None:
        try:
            return normalized_headers.index(name)
        except ValueError:
            return None

    source_idx = find_idx("source_field")
    target_idx = find_idx("target_field")
    type_idx = find_idx("data_type")
    nullable_idx = find_idx("nullable")
    default_idx = find_idx("default")
    natural_idx = find_idx("natural_key")
    source_table_idx = find_idx("source_table")
    source_system_idx = find_idx("source_system")
    notes_idx = find_idx("notes")

    # Seed from sources already captured (e.g. by a Sources reference table) so
    # the field table doesn't re-add them as thinner duplicates.
    sources_seen: set[str] = {s.get("table") for s in result["sources"] if s.get("table")}

    for line in data_lines:
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) < len(headers):
            continue

        # Skip empty rows
        if not any(cells):
            continue

        # Extract source table
        if source_table_idx is not None and cells[source_table_idx]:
            source_table = cells[source_table_idx]
            if source_table and source_table not in sources_seen:
                sources_seen.add(source_table)
                result["sources"].append({
                    "table": source_table,
                    "schema": None,
                    "alias": None,
                    # `is not None` — a Source System column at index 0 was
                    # previously treated as absent (`if 0` is falsy) and dropped.
                    "system": (
                        cells[source_system_idx]
                        if source_system_idx is not None and source_system_idx < len(cells)
                        else None
                    ),
                })

        # Extract field mapping
        field: dict[str, Any] = {}

        if source_idx is not None:
            field["source_expression"] = cells[source_idx] if source_idx < len(cells) else ""

        if target_idx is not None:
            field["target_name"] = cells[target_idx] if target_idx < len(cells) else ""

        if type_idx is not None:
            raw_type = cells[type_idx] if type_idx < len(cells) else "STRING"
            field["data_type"] = _normalize_data_type(raw_type)

        if nullable_idx is not None:
            nullable_val = cells[nullable_idx] if nullable_idx < len(cells) else ""
            field["nullable"] = nullable_val.lower() not in ("no", "false", "n")

        if default_idx is not None:
            field["default"] = cells[default_idx] if default_idx < len(cells) else None

        if natural_idx is not None:
            is_natural = cells[natural_idx] if natural_idx < len(cells) else ""
            field["is_natural_key"] = is_natural.lower() in ("yes", "true", "y", "x")
            if field["is_natural_key"] and field.get("target_name"):
                result["natural_keys"].append(field["target_name"])

        if notes_idx is not None:
            field["notes"] = cells[notes_idx] if notes_idx < len(cells) else ""

        if field.get("target_name"):
            result["fields"].append(field)

    return None


def _parse_joins_table(
    headers: list[str], data_lines: list[str], result: dict[str, Any]
) -> None:
    """Capture a `## Joins` reference table into ``result['joins']``.

    Each row carries a join name, type, source alias and a ``left = right``
    condition. The condition is split so the build step gets the exact join keys
    (e.g. ``region_ref -> d_region.RegionNaturalID``) instead of leaving the LLM
    to infer them.
    """
    idx = {h: i for i, h in enumerate(headers)}
    name_i = idx.get("join name", idx.get("join"))
    type_i = idx.get("type")
    src_i = idx.get("source")
    cond_i = idx.get("condition")
    if cond_i is None:
        return

    def cell(cells: list[str], i: int | None) -> str | None:
        if i is None or i >= len(cells):
            return None
        return cells[i] or None

    for line in data_lines:
        cells = [c.strip().strip("`").strip() for c in line.split("|")[1:-1]]
        if not any(cells) or cond_i >= len(cells):
            continue
        cond = cells[cond_i]
        if not cond:
            continue
        left = right = None
        if "=" in cond:
            left, _, right = cond.partition("=")
            left, right = left.strip(), right.strip()
        join = {
            "name": cell(cells, name_i),
            "type": (cell(cells, type_i) or "left").lower(),
            "source": cell(cells, src_i),
            "left": left,
            "right": right,
            "condition": cond,
        }
        if join["name"] or join["source"]:
            result["joins"].append(join)


def _parse_sources_table(
    headers: list[str], data_lines: list[str], result: dict[str, Any]
) -> None:
    """Capture a `## Sources` reference table (Table | Schema | Alias | Notes).

    Gives each source its alias + schema so the build step emits correct
    ``sources:`` blocks. Dedupes against any sources already collected.
    """
    idx = {h: i for i, h in enumerate(headers)}
    table_i = idx.get("table", idx.get("source table"))
    schema_i = idx.get("schema")
    alias_i = idx.get("alias")
    if table_i is None:
        return
    seen = {s.get("table") for s in result["sources"] if s.get("table")}

    def cell(cells: list[str], i: int | None) -> str | None:
        if i is None or i >= len(cells):
            return None
        return cells[i] or None

    for line in data_lines:
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if not any(cells) or table_i >= len(cells):
            continue
        tbl = cells[table_i]
        if not tbl or tbl in seen:
            continue
        seen.add(tbl)
        result["sources"].append({
            "table": tbl,
            "schema": cell(cells, schema_i),
            "alias": cell(cells, alias_i),
            "system": None,
        })


def _normalize_data_type(raw_type: str) -> str:
    """Normalize data type strings to standard types."""
    raw = raw_type.upper().strip()

    type_map = {
        "STRING": "string",
        "VARCHAR": "string",
        "CHAR": "string",
        "TEXT": "string",
        "INT": "integer",
        "INTEGER": "integer",
        "BIGINT": "long",
        "SMALLINT": "integer",
        "TINYINT": "integer",
        "DECIMAL": "decimal",
        "DEC": "decimal",
        "NUMERIC": "decimal",
        "FLOAT": "double",
        "DOUBLE": "double",
        "REAL": "double",
        "BOOLEAN": "boolean",
        "BOOL": "boolean",
        "DATE": "date",
        "DATETIME": "timestamp",
        "TIMESTAMP": "timestamp",
    }

    # Handle DECIMAL(p,s) format
    if raw.startswith("DECIMAL"):
        return "decimal"
    if raw.startswith("VARCHAR"):
        return "string"

    return type_map.get(raw, "string")


@tool(
    name="find_related_files",
    description="""Find files related to a table or entity.
    Searches for mapping files, YAML configs, and design documents.
    Use when implementing a new table to find existing artifacts.""",
)
def find_related_files(
    entity_name: str,
    root_path: str | None = None,
) -> dict[str, list[str]]:
    """Find files related to an entity name."""
    root = Path(root_path) if root_path else Path.cwd()
    entity_lower = entity_name.lower()

    result: dict[str, list[str]] = {
        "mapping_files": [],
        "yaml_configs": [],
        "design_docs": [],
        "notebooks": [],
        "plugins": [],
    }

    # Search for mapping files
    for p in root.glob("design/mapping/**/*.md"):
        if entity_lower in p.stem.lower():
            result["mapping_files"].append(str(p))

    for p in root.glob("design/mapping/**/*.MD"):
        if entity_lower in p.stem.lower():
            result["mapping_files"].append(str(p))

    # Search for YAML configs
    for p in root.glob("datalake/inputs/**/*.yaml"):
        if entity_lower in p.stem.lower():
            result["yaml_configs"].append(str(p))

    # Search for design documents
    for p in root.glob("design/**/*.drawio"):
        if entity_lower in p.stem.lower():
            result["design_docs"].append(str(p))

    for p in root.glob("design/**/*.png"):
        if entity_lower in p.stem.lower():
            result["design_docs"].append(str(p))

    # Search for notebooks
    for p in root.glob("platform/**/*.Notebook"):
        if entity_lower in p.stem.lower():
            result["notebooks"].append(str(p))

    return result


@tool(
    name="compare_schemas",
    description="""Compare two schemas (from YAML config and actual table).
    Returns differences in columns, types, and missing fields.
    Use for validation after table creation.""",
)
def compare_schemas(
    expected_columns: str,  # JSON string: [{"name": "col1", "type": "string"}, ...]
    actual_columns: str,    # JSON string: [{"name": "col1", "type": "string"}, ...]
) -> dict[str, Any]:
    """Compare expected vs actual schema."""
    import json

    expected = json.loads(expected_columns)
    actual = json.loads(actual_columns)

    expected_map = {c["name"].lower(): c for c in expected}
    actual_map = {c["name"].lower(): c for c in actual}

    missing_in_actual = []
    missing_in_expected = []
    type_mismatches = []

    for name, col in expected_map.items():
        if name not in actual_map:
            missing_in_actual.append(col)
        elif col.get("type", "").lower() != actual_map[name].get("type", "").lower():
            type_mismatches.append({
                "column": name,
                "expected_type": col.get("type"),
                "actual_type": actual_map[name].get("type"),
            })

    for name, col in actual_map.items():
        if name not in expected_map:
            missing_in_expected.append(col)

    return {
        "match": len(missing_in_actual) == 0 and len(type_mismatches) == 0,
        "missing_in_actual": missing_in_actual,
        "extra_in_actual": missing_in_expected,
        "type_mismatches": type_mismatches,
    }
