# Silver Mapping Doc Template

Template for a single silver-layer table mapping document. Mirrors the BM Fabric
Data Platform shape (`design/mapping/silver/<source_system>/<Name>.MD`) that the
build agents are tuned to. Used by the MappingParser + ConfigGenerator path
established under ADO #56292.

Replace every `<placeholder>` and the example rows with the real table.

---

## Document Title: [<Source System> <Table Name> Mapping]

## silver layer table

### Silver layer table containing <one-sentence description of the cleansed entity>.

### silver.<source_system>.<table_name>

> The fully-qualified target identifier. **`<source_system>` is the routing key**:
> the parser/generator uses it to write the YAML to
> `datalake/inputs/silver/<source_system>/<table_name>.yaml` and to set
> `extensions.source_system` on the YAML.
>
> Allowed values for `<source_system>`: `salesforce | sharepoint | adls | mapping | transform`.
> Anything else fails routing validation at build time.

#### Load Mode

- Incremental --> [<watermark_column>]

> Use `Full` if the table is reloaded every run. For `Incremental`, name the
> SOURCE watermark column in square brackets — the generator uses it to set
> `incremental.source_watermark_column`.

#### Join Graph (optional)

> Only fill this section for transform-style silver tables that fan in from
> multiple bronze sources. Single-source silvers can skip it.

- `<left_alias>.<column>` = `<right_alias>.<column>` (`<join_type>`)

#### Stage Chain

1. `base` (transformation) — project + cast the column list below.
2. `dedupe` (optional) — `dedupe_keep_last` partitioned by the natural key.
3. `check_duplicates` (optional) — fail/reject on duplicate natural keys.

> Add or remove stages as the table requires. The generator emits stages in
> this order; downstream gold mappings assume the silver is deduplicated.

#### Field Mapping

| Source System  | Source Table                       | Source Fields    | Target Field        | Natural Key | Data Type | IsNull? | DefaultValue   | Partition Field | Notes                          |
| -------------- | ---------------------------------- | ---------------- | ------------------- | ----------- | --------- | ------- | -------------- | --------------- | ------------------------------ |
| <SourceSystem> | bronze.<source_system>.<src_table> | <src_field>      | <target_field>      | Yes/No      | STRING    | Yes/No  | Unknown        | No              | Short purpose of this field.   |
| <SourceSystem> | bronze.<source_system>.<src_table> | <watermark_col>  | <target_watermark>  | No          | TIMESTAMP | No      | 1970-01-01T... | Yes             | Incremental Load               |

> Header conventions the parser recognises (case-insensitive): `Source System`,
> `Source Table`, `Source Fields`, `Target Field`, `Natural Key`, `Data Type`,
> `IsNull?`, `DefaultValue`, `Partition Field`, `Notes`.

#### Data Quality Rules (optional)

- `<target_field>` — `not_null` / `in_set [a,b,c]` / `regex ^...$` → `reject`

> These translate into `extensions.transform` / `extensions.on_violation`
> entries on the relevant column in the generated YAML.

---

## Notes for authors

- Keep `<source_system>` in the H3 (`### silver.<source_system>.<table>`) header
  consistent with the parent directory name — the parser cross-checks them.
- Bronze source schemas are conventionally `bronze_<source_system>` (in the
  silver workspace's lakehouse). The generator wires this up automatically.
- Gold dependencies on this silver table read from
  `silver.<source_system>.<table>` in the gold workspace, so the routing key
  doubles as the silver-side schema name.
