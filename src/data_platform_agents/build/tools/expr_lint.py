"""Deterministic column-reference linter for generated delta-gen YAML.

This catches the class of bug where a transformation-stage expression references
a TARGET column (a sibling output alias) instead of a SOURCE column. The engine
(deltagen / Spark) resolves expressions against the source schema only, so e.g.
`hash(AccountNaturalID)` fails at runtime with UNRESOLVED_COLUMN even though it
"reads" fine and an LLM dry-run might silently rewrite it to `hash(account_id)`.

The check is deterministic and dialect-independent: it does not execute SQL, it
resolves identifiers against the known source columns + target column names.
"""

from __future__ import annotations

import re

import yaml

# Tokens that are not column references.
_SQL_KEYWORDS = {
    "case", "when", "then", "else", "end", "and", "or", "not", "null", "is",
    "in", "like", "between", "cast", "as", "true", "false", "distinct", "over",
    "partition", "by", "order", "asc", "desc", "coalesce", "on", "from", "select",
}
_TYPES = {
    "string", "int", "integer", "long", "bigint", "double", "decimal", "float",
    "boolean", "bool", "date", "timestamp", "datetime", "varchar", "char",
}
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")


def _column_refs(expr: str) -> list[str]:
    """Extract candidate column identifiers from a SQL expression.

    Excludes function names (identifier immediately followed by '('), SQL
    keywords, type names, and string literals.
    """
    # Strip single-quoted string literals so their contents aren't parsed.
    no_strings = re.sub(r"'[^']*'", " ", expr)
    refs: list[str] = []
    for m in _IDENT.finditer(no_strings):
        ident = m.group(0)
        # function call? (next non-space char is '(')
        tail = no_strings[m.end():].lstrip()
        if tail.startswith("("):
            continue
        low = ident.lower()
        if low in _SQL_KEYWORDS or low in _TYPES:
            continue
        if ident.replace(".", "").isdigit():
            continue
        refs.append(ident)
    return refs


def lint_yaml_expressions(
    yaml_config: str,
    source_columns: list[str],
    source_alias: str = "src",
) -> list[str]:
    """Return a list of human-readable problems (empty = clean).

    Flags, per transformation-stage column expression:
      - a bare identifier that matches a TARGET column name (sibling alias) but
        is not a source column  -> must use the source column instead
      - a `<alias>.<col>` reference whose <col> is not in the source schema
    """
    try:
        doc = yaml.safe_load(yaml_config) or {}
    except Exception as e:
        return [f"YAML did not parse: {e}"]

    src_cols = {c.lower() for c in source_columns}
    problems: list[str] = []

    # Collect target column names across stages (the aliases being created).
    target_cols: set[str] = set()
    for stage in doc.get("stages", []) or []:
        for col in stage.get("columns", []) or []:
            if isinstance(col, dict) and col.get("name"):
                target_cols.add(col["name"].lower())

    for stage in doc.get("stages", []) or []:
        if stage.get("mode") and stage.get("mode") != "transformation":
            continue
        for col in stage.get("columns", []) or []:
            if not isinstance(col, dict):
                continue
            cname = col.get("name", "?")
            for inp in col.get("inputs", []) or []:
                if not isinstance(inp, dict):
                    continue
                expr = inp.get("expression")
                if not expr:
                    continue
                for ref in _column_refs(expr):
                    if "." in ref:
                        alias, _, colname = ref.rpartition(".")
                        if alias == source_alias and colname.lower() not in src_cols:
                            problems.append(
                                f"column '{cname}': expression references "
                                f"'{ref}', but '{colname}' is not a column of the "
                                f"source. Source columns: {sorted(source_columns)}"
                            )
                    else:
                        # bare identifier
                        if ref.lower() in src_cols:
                            continue  # fine — a source column used unqualified
                        if ref.lower() in target_cols:
                            problems.append(
                                f"column '{cname}': expression '{expr}' references "
                                f"target column '{ref}' (a sibling output), which the "
                                f"engine cannot resolve. Use the underlying source "
                                f"column instead (e.g. {source_alias}.<source_col>)."
                            )
                        # unknown bare identifiers are left alone (could be a
                        # function/macro we don't model) to avoid false positives.
    return problems
