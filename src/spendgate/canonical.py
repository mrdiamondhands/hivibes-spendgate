"""Canonical JSON and SHA-256 helpers.

Hash rules match receipt format v1 and the human override log:
UTF-8, keys sorted by Unicode code point, compact separators, integers only.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

MAX_SAFE_INT = 9007199254740991
GENESIS_PREV_HASH = "0" * 64


class CanonicalError(ValueError):
    """Value cannot be hashed under the canonical JSON rules."""


def _assert_json_value(value: Any, path: str) -> None:
    if value is None or isinstance(value, str) or isinstance(value, bool):
        return
    if isinstance(value, int) and not isinstance(value, bool):
        if abs(value) > MAX_SAFE_INT:
            raise CanonicalError(f"{path}: integer is outside the safe range")
        return
    if isinstance(value, float):
        raise CanonicalError(f"{path}: non-integer numbers are not allowed")
    if isinstance(value, list):
        for index, item in enumerate(value):
            _assert_json_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalError(f"{path}: object keys must be strings")
            _assert_json_value(item, f"{path}.{key}")
        return
    raise CanonicalError(f"{path}: unsupported JSON value type {type(value).__name__}")


def canonical_json(obj: Any) -> str:
    _assert_json_value(obj, "$")
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_object(obj: Any) -> str:
    return sha256_hex(canonical_json(obj))
