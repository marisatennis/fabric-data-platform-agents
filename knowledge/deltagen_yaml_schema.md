# Delta-Gen YAML Configuration Schema

This document describes the complete schema for delta-gen YAML configuration files.

## Top-Level Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Table identifier (e.g., "d_contact") |
| `layer` | string | Yes | Data layer: "bronze", "silver", or "gold" |
| `target_schema` | string | Yes | Target schema (e.g., "dimension", "fact") |
| `description` | string | Yes | Human-readable description |

## Policies Section

```yaml
policies:
  optimisation:
    load_mode: merge           # append, overwrite, merge
    merge_strategy: scd_type2  # update_all, update_changed, insert_only, scd_type2
    effective_date_col: Valid_From  # SCD2 only
    end_date_col: Valid_To          # SCD2 only
    current_flag_col: Is_Current    # SCD2 only
    hash_columns:              # Columns to track for changes
      - column1
      - column2
  creation:
    notebook_name: gold-template
  orchestration:
    batch: 1
    order: 2
    active: true
```

### Merge Strategies

| Strategy | Description |
|----------|-------------|
| `update_all` | Update all columns on match |
| `update_changed` | Update only changed columns |
| `insert_only` | Insert new records only |
| `scd_type2` | Slowly Changing Dimension Type 2 |

## Incremental Section

```yaml
incremental:
  filter_mode: watermark
  source_watermark_column: last_modified_date  # Column in source
  watermark_column: LastModifiedDate           # Column in target
```

## Data Quality Section

```yaml
dq:
  rejected_table: ${defaults.dq.rejected_table}
  duplicates_table: ${defaults.dq.duplicates_table}
  log_sample_size: ${defaults.dq.log_sample_size}
```

## Extensions Section

```yaml
extensions:
  design_mapping: design/mapping/gold/dimension/D_Contact.MD
  source_system: salesforce
```

## Sources Section

```yaml
sources:
  - name: src              # Alias for referencing in expressions
    catalog: gold          # Catalog name
    schema: silver_salesforce  # Schema name
    table: contact         # Table name
  - name: account          # Join source
    catalog: gold
    schema: silver_salesforce
    table: account
```

## Stages Section

Stages are processed in order. Each stage can be a transformation or plugin stage.

### Transformation Stage

```yaml
stages:
  - name: build_table
    mode: transformation
    joins:                 # Optional joins
      - name: account_join
        type: left         # left, right, inner, full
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
        natural: true      # Mark as natural key
        inputs:
          - source: src
            column: source_column
          # OR expression
          - expression: "cast(src.field as string)"
        extensions:
          transform: not_null
          on_null: reject
        description: "Column description"
```

### Plugin Stage

```yaml
stages:
  - name: dedupe_records
    extensions:
      stage_plugin: dedupe_keep_last
      partition_by:
        - NaturalKey
      order_by: LastModifiedDate
      order_desc: true
```

## Column Definitions

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Column name |
| `data_type` | string | Yes | Data type |
| `nullable` | boolean | No | Allow nulls (default: true) |
| `default` | any | No | Default value for nulls |
| `natural` | boolean | No | Mark as natural key |
| `inputs` | array | Yes | Source definition |
| `extensions` | object | No | Transform configuration |
| `description` | string | No | Column description |

### Data Types

- `string` - Text data
- `integer` - 32-bit integer
- `long` - 64-bit integer
- `double` - Double precision float
- `decimal` - Decimal number
- `boolean` - True/false
- `date` - Date without time
- `timestamp` - Date with time

### Input Types

Source column reference:
```yaml
inputs:
  - source: src
    column: source_column
```

Expression:
```yaml
inputs:
  - expression: "cast(src.field as string)"
```

## Column Extensions (Plugins)

### not_null Plugin
```yaml
extensions:
  transform: not_null
  on_null: reject    # reject, warn, fill
  fill_value: "Unknown"  # Required if on_null=fill
```

### in_set Plugin
```yaml
extensions:
  transform: in_set
  allowed_values: ["ACTIVE", "INACTIVE", "PENDING"]
  on_violation: reject  # reject, warn, fill
  fill_value: "Unknown"
```

### mask_email Plugin
```yaml
extensions:
  transform: mask_email
```

## Stage Plugins

### dedupe_keep_last
```yaml
extensions:
  stage_plugin: dedupe_keep_last
  partition_by:
    - key_column
  order_by: date_column
  order_desc: true
```

### check_duplicates
```yaml
extensions:
  stage_plugin: check_duplicates
  natural_keys:
    - NaturalKey
  on_duplicate: reject  # reject, warn
```

### delta_load
```yaml
extensions:
  stage_plugin: delta_load
  natural_keys: [customer_id]
  watermark_column: modified_date
  target_table: silver.customer_dim
```

## Variable Substitution

Use `${path.to.value}` syntax for defaults:

```yaml
default: ${defaults.columns.default_string}
rejected_table: ${defaults.dq.rejected_table}
```

Common variables:
- `${defaults.columns.default_string}` - "Unknown"
- `${defaults.columns.default_date}` - "1900-01-01"
- `${defaults.columns.default_integer}` - -1
- `${defaults.dq.rejected_table}` - Logging table name
- `${defaults.dq.duplicates_table}` - Duplicates log table
- `${defaults.dq.log_sample_size}` - Number of samples to log
