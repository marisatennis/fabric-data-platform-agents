"""Tools for agent interactions with external systems."""

from .ado_tools import (
    ADOClient,
    add_work_item_comment,
    create_work_item,
    get_work_item,
    link_pr_to_work_item,
    query_work_items,
    update_work_item,
)
from .fabric_tools import (
    FabricClient,
    execute_notebook,
    get_notebook_output,
    get_table_schema,
    list_lakehouse_tables,
    run_spark_sql,
)
from .file_tools import (
    list_files,
    parse_mapping_file,
    read_file,
    validate_yaml,
    write_file,
)

__all__ = [
    # ADO
    "ADOClient",
    "create_work_item",
    "get_work_item",
    "update_work_item",
    "query_work_items",
    "add_work_item_comment",
    "link_pr_to_work_item",
    # Fabric
    "FabricClient",
    "execute_notebook",
    "get_notebook_output",
    "get_table_schema",
    "list_lakehouse_tables",
    "run_spark_sql",
    # Files
    "read_file",
    "write_file",
    "list_files",
    "parse_mapping_file",
    "validate_yaml",
]
