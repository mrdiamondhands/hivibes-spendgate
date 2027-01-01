"""Write drill receipts in the action-refusal-log record format."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ksdrill.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object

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


class ReceiptLogError(ValueError):
    """Receipt log cannot be read or written."""


def format_ts(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def read_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReceiptLogError(f"log line {line_number} is not valid JSON") from exc
        if not isinstance(record, dict):
            raise ReceiptLogError(f"log line {line_number} is not an object")
        records.append(record)
    return records


class DrillReceiptLog:
    """Append-only writer for action-refusal-log records."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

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
    ) -> dict[str, Any]:
        if outcome not in OUTCOMES:
            raise ReceiptLogError(f"unknown outcome {outcome!r}")
        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "event_id": "evt_" + uuid.uuid4().hex[:16],
            "timestamp": timestamp or format_ts(utc_now()),
            "agent_id": agent_id,
            "requested_action": requested_action,
            "outcome": outcome,
            "reason": reason,
            "rule_ref": rule_ref,
            "approver_role": approver_role,
            "plan": plan,
        }
        records = read_records(self.path)
        record["prev_hash"] = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
        try:
            body = dict(record)
            record["record_hash"] = hash_object(body)
        except CanonicalError as exc:
            raise ReceiptLogError(str(exc)) from exc
        line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return record
