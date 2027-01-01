"""Detect secrets and card numbers so they are never written to the log."""

from __future__ import annotations

import re
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9]{8,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
)

# A card-like run must stand alone. Do not treat a slice of a longer digit
# or hex string, such as a SHA-256 hash, as a card number.
_CARD_CANDIDATE = re.compile(r"(?<![0-9A-Fa-f])(?:\d[ \-]*){13,19}(?![0-9A-Fa-f])")


def _luhn_ok(digits: str) -> bool:
    total = 0
    reverse = digits[::-1]
    for index, char in enumerate(reverse):
        value = ord(char) - 48
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def looks_like_card_number(text: str) -> bool:
    for match in _CARD_CANDIDATE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return False


def looks_like_secret(text: str) -> bool:
    if not text:
        return False
    if looks_like_card_number(text):
        return True
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def flag_secret_patterns(value: Any, path: str = "$") -> list[str]:
    """Return paths whose text matches a common secret or card-number pattern."""
    hits: list[str] = []
    if isinstance(value, str):
        if looks_like_secret(value):
            hits.append(path)
        return hits
    if isinstance(value, list):
        for index, item in enumerate(value):
            hits.extend(flag_secret_patterns(item, f"{path}[{index}]"))
        return hits
    if isinstance(value, dict):
        for key, item in value.items():
            hits.extend(flag_secret_patterns(item, f"{path}.{key}"))
        return hits
    return hits


def reject_sensitive_fields(fields: dict[str, object]) -> str | None:
    """Return a field name if any value looks like a secret or card number."""
    for name, value in fields.items():
        if flag_secret_patterns(value, name):
            return name
    return None
