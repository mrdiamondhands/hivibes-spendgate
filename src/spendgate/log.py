"""Append-only SHA-256 hash-chained decision log."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from spendgate.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from spendgate.secrets import reject_sensitive_fields

SCHEMA_VERSION = "0.1"
LOG_NAME = "decisions.jsonl"
RECEIPT_CHAIN_NAME = "receipts.json"
STOP_FALLBACK_NAME = "stop-fallback.jsonl"
RECORDKEEPING_NOTE = (
    "SHA-256 hash-chained tamper-evident receipts, "
    "not a SEC Rule 17a-4 compliant recordkeeping archive."
)
SCOPE = "A documented spend-decision record, not legal advice or a certification."

DECISIONS = (
    "allowed",
    "blocked_by_cap",
    "held_for_approval",
    "approved",
    "declined",
    "stopped",
    "restarted",
    "paused",
    "rollcall",
    "quarantined",
    "confirmed",
    "reviewed",
)


class LogError(ValueError):
    """Log cannot be read or written. Callers must fail closed."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_ts(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def log_path(state_dir: Path) -> Path:
    return state_dir / LOG_NAME


def receipt_chain_path(state_dir: Path) -> Path:
    return state_dir / RECEIPT_CHAIN_NAME


def stop_fallback_path(state_dir: Path) -> Path:
    return state_dir / STOP_FALLBACK_NAME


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


def append_record(path: Path, fields: dict[str, Any]) -> dict[str, Any]:
    sensitive = reject_sensitive_fields(fields)
    if sensitive:
        raise LogError(f"refusing to log a secret or card number in {sensitive}")

    records = read_records(path)
    prev_hash = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
    record = dict(fields)
    record["schema_version"] = SCHEMA_VERSION
    record["prev_hash"] = prev_hash
    try:
        record["record_hash"] = _record_hash(record)
    except CanonicalError as exc:
        raise LogError(str(exc)) from exc

    line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise LogError(f"cannot append log: {exc}") from exc
    return record


def receipt_from_record(record: dict[str, Any], tenant_id: str, sequence: int, prev_hash: str) -> dict[str, Any]:
    payload = {
        "decision": record.get("decision"),
        "reason_code": record.get("reason_code"),
        "agent_id": record.get("agent_id"),
        "billing_agent_id": record.get("billing_agent_id"),
        "action": record.get("action"),
        "amount_minor": record.get("amount_minor"),
        "currency": record.get("currency"),
        "payee": record.get("payee"),
        "hold_id": record.get("hold_id"),
        "actor_id": record.get("actor_id"),
        "warning": record.get("warning"),
        "record_id": record.get("record_id"),
        "record_hash": record.get("record_hash"),
    }
    payload_sha256 = hash_object(payload)
    recorded_at = record["timestamp"]
    receipt_id_seed = hash_object(
        {
            "payload_sha256": payload_sha256,
            "recorded_at": recorded_at,
            "sequence": sequence,
            "tenant_id": tenant_id,
        }
    )
    receipt = {
        "schema_version": "1.0",
        "receipt_id": "rcpt_" + receipt_id_seed[:24],
        "tenant_id": tenant_id,
        "sequence": sequence,
        "prev_hash": prev_hash,
        "recorded_at": recorded_at,
        "event_type": "spendgate_decision",
        "payload": payload,
        "payload_sha256": payload_sha256,
        "hash_algorithm": "sha256",
        "recordkeeping_note": RECORDKEEPING_NOTE,
        "scope": SCOPE,
    }
    receipt["receipt_hash"] = hash_object(receipt)
    return receipt


def write_receipt_chain(state_dir: Path, tenant_id: str) -> dict[str, Any]:
    records = read_records(log_path(state_dir))
    receipts: list[dict[str, Any]] = []
    prev_hash = GENESIS_PREV_HASH
    for sequence, record in enumerate(records):
        receipt = receipt_from_record(record, tenant_id, sequence, prev_hash)
        receipts.append(receipt)
        prev_hash = receipt["receipt_hash"]
    chain = {
        "schema_version": "1.0",
        "tenant_id": tenant_id,
        "receipt_count": len(receipts),
        "head_hash": prev_hash if receipts else GENESIS_PREV_HASH,
        "receipts": receipts,
    }
    path = receipt_chain_path(state_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(chain, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return chain
