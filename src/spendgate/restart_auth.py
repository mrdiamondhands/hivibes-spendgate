"""Two-person restart signatures bound to the reviewed configuration.

Restart needs two distinct signers: a reviewer and the owner. Each signer
holds a separate HMAC-SHA256 key. Both signatures cover the same payload,
including the SHA-256 hash of the exact configuration that was reviewed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

from spendgate.canonical import CanonicalError, canonical_json

RESTART_KEYS_NAME = "restart-keys.json"


class RestartAuthError(ValueError):
    """Restart signatures are missing or cannot be verified."""


def config_digest(path: str | Path) -> str:
    """Return the SHA-256 hex digest of the configuration file bytes."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def restart_payload(
    *,
    role: str,
    signer: str,
    config_hash: str,
    agent_id: str | None,
    collector_id: str | None,
) -> dict[str, Any]:
    return {
        "action": "restart",
        "role": role,
        "signer": signer,
        "config_hash": config_hash,
        "agent_id": agent_id or "",
        "collector_id": collector_id or "",
    }


def sign_restart(key: str, payload: dict[str, Any]) -> str:
    if not isinstance(key, str) or not key:
        raise RestartAuthError("restart signing key is missing")
    try:
        message = canonical_json(payload).encode("utf-8")
    except CanonicalError as exc:
        raise RestartAuthError(str(exc)) from exc
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def signatures_match(actual: str | None, expected: str) -> bool:
    if not isinstance(actual, str) or not actual or not expected:
        return False
    if len(actual) != len(expected):
        return False
    return hmac.compare_digest(actual, expected)


def restart_keys_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / RESTART_KEYS_NAME


def new_restart_key() -> str:
    return secrets.token_urlsafe(32)


def load_restart_keys(state_dir: str | Path) -> dict[str, str]:
    path = restart_keys_path(state_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RestartAuthError(f"cannot read restart keys: {exc}") from exc
    if not isinstance(data, dict):
        raise RestartAuthError("restart keys file is not an object")
    keys: dict[str, str] = {}
    for signer, key in data.items():
        if isinstance(signer, str) and isinstance(key, str) and signer and key:
            keys[signer] = key
    return keys


def write_restart_keys(state_dir: str | Path, keys: dict[str, str]) -> Path:
    path = restart_keys_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(keys, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def ensure_restart_keys(state_dir: str | Path, signer_ids: list[str] | tuple[str, ...]) -> dict[str, str]:
    keys = load_restart_keys(state_dir)
    changed = False
    for signer in signer_ids:
        if signer not in keys:
            keys[signer] = new_restart_key()
            changed = True
    if changed or not restart_keys_path(state_dir).exists():
        write_restart_keys(state_dir, keys)
    return keys
