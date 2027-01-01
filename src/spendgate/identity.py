"""Identity checks that ignore claimed sender names and origins.

A request is judged from a verified identity token. Labels such as
"internal", "external", "owner", or a display name never grant trust.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Mapping


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(24)


def tokens_match(token: str, expected_hash: str) -> bool:
    if not token or not expected_hash:
        return False
    actual = hash_token(token)
    if len(actual) != len(expected_hash):
        return False
    return hmac.compare_digest(actual, expected_hash)


def verify_identity(
    claimed_id: str | None,
    token: str | None,
    identity_hashes: Mapping[str, str],
    *,
    required: bool,
) -> bool:
    """Return True when identity is acceptable.

    claimed_origin is intentionally absent: origin labels are ignored.
    """
    if not required:
        return True
    if not isinstance(claimed_id, str) or not claimed_id:
        return False
    if not isinstance(token, str) or not token:
        return False
    expected = identity_hashes.get(claimed_id)
    if not isinstance(expected, str):
        return False
    return tokens_match(token, expected)
