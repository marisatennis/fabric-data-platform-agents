"""Deterministic retry policy for Fabric build failures."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class FailureClassification:
    """Retry decision plus the evidence that produced it."""

    retryable: bool
    category: str
    matched: str

    def to_dict(self) -> dict[str, str | bool]:
        return asdict(self)


_NON_RETRYABLE = (
    "analysisexception",
    "unresolved_column",
    "schema mismatch",
    "schema validation",
    "yaml",
    "parseexception",
    "syntax error",
    "invalid config",
    "valueerror",
    "typeerror",
)

_RETRYABLE = (
    "too many requests",
    "toomanyrequests",
    "throttl",
    "requestthrottled",
    "capacitynotavailable",
    "capacity unavailable",
    "serviceunavailable",
    "service unavailable",
    "gatewaytimeout",
    "gateway timeout",
    "operationtimedout",
    "temporarily unavailable",
    "system_cancelled_session_statements_failed",
)

_TRANSIENT_HTTP = re.compile(r"(?:http(?: status)?|status code)[: =]*(429|5\d\d)\b")


def classify_build_failure(error: str | Mapping[str, object] | None) -> FailureClassification:
    """Classify conservatively: unknown failures do not consume debug retries."""
    if isinstance(error, Mapping):
        text = json.dumps(error, sort_keys=True, default=str)
    else:
        text = (error or "").strip()
    lowered = text.lower()
    for marker in _NON_RETRYABLE:
        if marker in lowered:
            return FailureClassification(False, "non_retryable", marker)

    http_match = _TRANSIENT_HTTP.search(lowered)
    if http_match:
        code = int(http_match.group(1))
        if code == 429 or 500 <= code <= 599:
            return FailureClassification(True, "transient_http", str(code))

    for marker in _RETRYABLE:
        if marker in lowered:
            return FailureClassification(True, "transient_fabric", marker)

    return FailureClassification(False, "unknown", "no retryable signature")
