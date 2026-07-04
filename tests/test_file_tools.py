"""Tests for file tools."""

import pytest
from pathlib import Path

from data_platform_agents.build.tools.file_tools import (
    parse_mapping_file,
    validate_yaml,
    _parse_mapping_content,
    _normalize_data_type,
)


class TestNormalizeDataType:
    """Tests for data type normalization."""

    def test_string_types(self):
        assert _normalize_data_type("STRING") == "string"
        assert _normalize_data_type("VARCHAR") == "string"
        assert _normalize_data_type("CHAR") == "string"
        assert _normalize_data_type("TEXT") == "string"

    def test_integer_types(self):
        assert _normalize_data_type("INT") == "integer"
        assert _normalize_data_type("INTEGER") == "integer"

    def test_decimal_types(self):
        assert _normalize_data_type("DECIMAL") == "decimal"
        assert _normalize_data_type("DEC") == "decimal"
        assert _normalize_data_type("DECIMAL(18,2)") == "decimal"

    def test_boolean_types(self):
        assert _normalize_data_type("BOOLEAN") == "boolean"
        assert _normalize_data_type("BOOL") == "boolean"

    def test_date_types(self):
        assert _normalize_data_type("DATE") == "date"
        assert _normalize_data_type("TIMESTAMP") == "timestamp"
        assert _normalize_data_type("DATETIME") == "timestamp"


class TestValidateYaml:
    """Tests for YAML validation."""

    def test_valid_yaml(self):
        yaml_content = """
name: d_contact
layer: gold
target_schema: dimension
"""
        result = validate_yaml(yaml_content)
        assert result["valid"] is True
        assert result["errors"] == []
        assert "name" in result["keys"]

    def test_invalid_yaml(self):
        yaml_content = """
name: d_contact
  invalid_indent: value
layer: gold
"""
        result = validate_yaml(yaml_content)
        assert result["valid"] is False
        assert len(result["errors"]) > 0


class TestParseMappingContent:
    """Tests for mapping file parsing."""

    def test_simple_mapping(self):
        content = """
# Document Title: [Contact Dimension]

## silver layer table

### D_Contact

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue |
|--------------|--------------|---------------|--------------|-------------|-----------|---------|--------------|
| Salesforce | bronze.salesforce.contact | contact_id | ContactID | Yes | STRING | No | Unknown |
| Salesforce | bronze.salesforce.contact | name | Name | | STRING | No | Unknown |
"""
        result = _parse_mapping_content(content, "test.MD")

        assert result["table_name"] == "test"
        assert len(result["fields"]) == 2
        assert result["fields"][0]["target_name"] == "ContactID"
        assert result["fields"][0]["is_natural_key"] is True
        assert "ContactID" in result["natural_keys"]

    def test_incremental_mode_detection(self):
        content = """
#### Load Mode
Incremental load based on [_source_modified]

| Source Table | Source Fields | Target Field | Data Type |
|--------------|---------------|--------------|-----------|
| src | id | ID | STRING |
"""
        result = _parse_mapping_content(content, "test.MD")

        assert result["load_mode"] == "incremental"
        assert result["watermark_column"] == "source_modified"


class TestParseJoinsAndSources:
    """Joins/Sources reference tables are captured as structure (#56413)."""

    def test_joins_and_sources_captured(self):
        content = """# Document Title: [AUM Snapshot Fact]

### gold.fact.f_aum_snapshot

## Sources

| Table | Schema | Alias | Notes |
| --- | --- | --- | --- |
| silver.finance.aum_snapshot | silver_finance | src | snapshot |
| gold.dimension.d_region | dimension | d_region | region dim |

## Joins

| Join Name | Type | Source | Condition | Notes |
| --- | --- | --- | --- | --- |
| join_region | LEFT | d_region | `region_ref = d_region.RegionNaturalID` | |

## Field mapping

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue |
| --- | --- | --- | --- | --- | --- | --- | --- |
| finance | silver.finance.aum_snapshot | region_ref | _region_ref | No | STRING | No | |
| dimension | gold.dimension.d_region | COALESCE(d_region.RegionID, 'NO_REGION') | FK_RegionID | No | STRING | No | NO_REGION |
"""
        result = _parse_mapping_content(content, "gold/fact/F_Aum_Snapshot.MD")

        # join captured with the EXACT keys from the doc (not inferred)
        assert len(result["joins"]) == 1
        j = result["joins"][0]
        assert j["name"] == "join_region"
        assert j["type"] == "left"
        assert j["source"] == "d_region"
        assert j["left"] == "region_ref"
        assert j["right"] == "d_region.RegionNaturalID"

        # sources carry alias + schema, deduped (not re-added by the field table)
        src = {s["table"]: s for s in result["sources"]}
        assert len(result["sources"]) == 2
        assert src["silver.finance.aum_snapshot"]["alias"] == "src"
        assert src["gold.dimension.d_region"]["schema"] == "dimension"

        # the field mapping table is still parsed normally
        assert any(f["target_name"] == "FK_RegionID" for f in result["fields"])

    def test_source_system_first_column_not_dropped(self):
        # regression: a Source System column at index 0 was treated as absent
        # (`if 0` is falsy) and the per-source system tag was dropped.
        content = """# Document Title: [X]

## gold layer table

| Source System | Source Table | Source Fields | Target Field | Data Type |
| --- | --- | --- | --- | --- |
| finance | silver.finance.aum_snapshot | aum | AUM | DECIMAL |
"""
        result = _parse_mapping_content(content, "test.MD")
        assert any(s["system"] == "finance" for s in result["sources"])


class TestIntegration:
    """Integration tests for file tools."""

    @pytest.fixture
    def sample_mapping_file(self, tmp_path):
        """Create a sample mapping file for testing."""
        content = """# Document Title: [Test Contact Dimension]

## gold layer table

### D_Contact

#### Load Mode
Incremental load retaining the latest record per natural key based on [last_modified_date]

| Source System | Source Table | Source Fields | Target Field | Natural Key | Data Type | IsNull? | DefaultValue | Notes |
|--------------|--------------|---------------|--------------|-------------|-----------|---------|--------------|-------|
| Salesforce | gold.silver_salesforce.contact | contact_id | ContactID | Yes | STRING | No | Unknown | Primary key |
| Salesforce | gold.silver_salesforce.contact | fca_number | FCANumber | Yes | STRING | No | Unknown | Natural key |
| Salesforce | gold.silver_salesforce.contact | name | Name | | STRING | No | Unknown | |
| Salesforce | gold.silver_salesforce.contact | email | Email | | STRING | Yes | | |
| Salesforce | gold.silver_salesforce.contact | last_modified_date | LastModifiedDate | | TIMESTAMP | No | 1900-01-01 | Watermark |
"""
        file_path = tmp_path / "D_Contact.MD"
        file_path.write_text(content)
        return str(file_path)

    def test_parse_mapping_file(self, sample_mapping_file):
        """Test parsing a complete mapping file."""
        result = parse_mapping_file(sample_mapping_file)

        assert result["layer"] == "gold"
        assert result["load_mode"] == "incremental"
        assert len(result["fields"]) == 5
        assert len(result["natural_keys"]) == 2
        assert "ContactID" in result["natural_keys"]
        assert "FCANumber" in result["natural_keys"]
