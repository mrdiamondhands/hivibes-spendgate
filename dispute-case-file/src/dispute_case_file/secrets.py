"""Refuse secrets, card numbers, and ID-document markers. Never store them."""

from __future__ import annotations

import re
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9]{8,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(r"(?i)\b(passport|driver'?s license|national id|ssn)\b"),
)
_CARD_CANDIDATE = re.compile(r"(?<![0-9A-Fa-f])(?:\d[ \-]*){13,19}(?![0-9A-Fa-f])")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for index, char in enumerate(digits[::-1]):
        value = ord(char) - 48
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def looks_like_secret(text: str) -> bool:
    if not text:
        return False
    for match in _CARD_CANDIDATE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


_SKIP_KEYS = {
    "record_hash",
    "prev_hash",
    "head_hash",
    "receipt_hash",
    "evidence_hash",
    "case_hash",
    "record_id",
    "case_id",
}


def reject_sensitive(value: Any) -> bool:
    if isinstance(value, str):
        return looks_like_secret(value)
    if isinstance(value, list):
        return any(reject_sensitive(item) for item in value)
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _SKIP_KEYS:
                continue
            if reject_sensitive(item):
                return True
        return False
    return False
