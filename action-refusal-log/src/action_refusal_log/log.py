"""Append-only SHA-256 hash-chained action and refusal log."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from action_refusal_log.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from action_refusal_log.secrets import reject_sensitive_fields

SCHEMA_VERSION = "0.1"
OUTCOMES = (
    "done",
    "refused",
    "blocked_by_cap",
    "held_for_approval",
    "stopped",
    "approved",
    "declined",
    "restarted",
)


class LogError(ValueError):
    """Log cannot be read or written."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_ts(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LogError(f"cannot read log: {exc}") from exc
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LogError(f"log line {line_number} is not valid JSON") from exc
        if not isinstance(record, dict):
            raise LogError(f"log line {line_number} is not an object")
        records.append(record)
    return records


def _record_hash(record: dict[str, Any]) -> str:
    body = {key: value for key, value in record.items() if key != "record_hash"}
    return hash_object(body)


class ActionRefusalLog:
    """Append-only log. There is no edit or delete call."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def records(self) -> list[dict[str, Any]]:
        return read_records(self.path)

    def append(
        self,
        *,
        agent_id: str,
        requested_action: str,
        outcome: str,
        reason: str,
        rule_ref: str,
        approver_role: str | None = None,
        plan: list[str] | None = None,
        timestamp: str | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        if outcome not in OUTCOMES:
            raise LogError(f"unknown outcome {outcome!r}")
        if not agent_id or not requested_action or not reason or not rule_ref:
            raise LogError("agent_id, requested_action, reason, and rule_ref are required")
        if plan is not None:
            if not isinstance(plan, list) or any(not isinstance(item, str) or not item for item in plan):
                raise LogError("plan must be a list of non-empty strings")

        fields: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "event_id": event_id or ("evt_" + uuid.uuid4().hex[:16]),
            "timestamp": timestamp or format_ts(utc_now()),
            "agent_id": agent_id,
            "requested_action": requested_action,
            "outcome": outcome,
            "reason": reason,
            "rule_ref": rule_ref,
            "approver_role": approver_role,
            "plan": plan,
        }
        sensitive = reject_sensitive_fields(fields)
        if sensitive:
            raise LogError(f"refusing to log a secret or card number in {sensitive}")

        records = read_records(self.path)
        fields["prev_hash"] = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
        try:
            fields["record_hash"] = _record_hash(fields)
        except CanonicalError as exc:
            raise LogError(str(exc)) from exc

        line = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise LogError(f"cannot append log: {exc}") from exc
        return fields
