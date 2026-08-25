"""Deterministic approval gate for executable Delta Gen YAML semantics."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import yaml


_NON_EXECUTABLE_KEYS = {"description"}


def _canonical(value: Any, *, parent: str = "") -> Any:
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            if key in _NON_EXECUTABLE_KEYS:
                continue
            # Mapping-document location is provenance, not runtime behaviour.
            if parent == "extensions" and key == "design_mapping":
                continue
            out[key] = _canonical(child, parent=str(key))
        return out
    if isinstance(value, list):
        return [_canonical(item, parent=parent) for item in value]
    return value


def executable_yaml_contract(yaml_text: str) -> Any:
    parsed = yaml.safe_load(yaml_text)
    if not isinstance(parsed, dict):
        raise ValueError("Delta Gen YAML must have a mapping at the top level")
    return _canonical(parsed)


def _fingerprint(contract: Any) -> str:
    encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _diff(left: Any, right: Any, path: str = "$") -> list[str]:
    if type(left) is not type(right):
        return [f"{path}: generated type {type(left).__name__} != approved {type(right).__name__}"]
    if isinstance(left, dict):
        differences: list[str] = []
        for key in sorted(set(left) | set(right)):
            child_path = f"{path}.{key}"
            if key not in left:
                differences.append(f"{child_path}: missing from generated")
            elif key not in right:
                differences.append(f"{child_path}: unapproved generated field")
            else:
                differences.extend(_diff(left[key], right[key], child_path))
        return differences
    if isinstance(left, list):
        differences: list[str] = []
        if len(left) != len(right):
            differences.append(
                f"{path}: generated length {len(left)} != approved {len(right)}"
            )
        for index, (left_item, right_item) in enumerate(zip(left, right)):
            differences.extend(_diff(left_item, right_item, f"{path}[{index}]"))
        return differences
    if left != right:
        return [f"{path}: generated {left!r} != approved {right!r}"]
    return []


def compare_executable_yaml(generated: str, approved: str) -> dict[str, Any]:
    generated_contract = executable_yaml_contract(generated)
    approved_contract = executable_yaml_contract(approved)
    differences = _diff(generated_contract, approved_contract)
    return {
        "passed": not differences,
        "generated_fingerprint": _fingerprint(generated_contract),
        "approved_fingerprint": _fingerprint(approved_contract),
        "differences": differences,
    }
