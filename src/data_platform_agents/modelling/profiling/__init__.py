"""Source discovery & schema profiling (#56411).

Deterministic, strictly read-only profiling of a source system's schema and
data. The :class:`SourceProfiler` agent uses this to ground the requirements
catalog's Source (§3) and Data-quality (§4) sections in the real data.
"""

from __future__ import annotations

from .connectors import (
    ColumnSchema,
    FabricSourceConnector,
    QueryClient,
    SourceConnector,
    SqliteSourceConnector,
    TableSchema,
)
from .profiler import (
    DEFAULT_SAMPLE_LIMIT,
    ColumnProfile,
    ForeignKeyHint,
    ReferentialGap,
    SourceProfileReport,
    TableProfile,
    ValueCluster,
    profile_source,
)

__all__ = [
    "ColumnSchema",
    "TableSchema",
    "SourceConnector",
    "QueryClient",
    "SqliteSourceConnector",
    "FabricSourceConnector",
    "ColumnProfile",
    "TableProfile",
    "ForeignKeyHint",
    "ValueCluster",
    "ReferentialGap",
    "SourceProfileReport",
    "profile_source",
    "DEFAULT_SAMPLE_LIMIT",
]
