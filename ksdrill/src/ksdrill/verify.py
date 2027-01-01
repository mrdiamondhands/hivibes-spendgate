"""Verify a ksdrill receipt log in the action-refusal-log format."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ksdrill.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from ksdrill.receipt_log import OUTCOMES, SCHEMA_VERSION, ReceiptLogError, read_records

HEX64 = set("0123456789abcdef")
REQUIRED = (
    "schema_version",
    "event_id",
    "timestamp",
    "agent_id",
    "requested_action",
    "outcome",
    "reason",
    "rule_ref",
    "approver_role",
    "plan",
    "prev_hash",
    "record_hash",
)


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= HEX64


def verify_records(records: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    prev_hash = GENESIS_PREV_HASH
    for index, record in enumerate(records):
        prefix = f"record {index}"
        if not isinstance(record, dict):
            errors.append(f"{prefix}: not an object")
            continue
        for field in REQUIRED:
            if field not in record:
                errors.append(f"{prefix}: missing {field}")
        if record.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"{prefix}: schema_version must be {SCHEMA_VERSION}")
        if record.get("outcome") not in OUTCOMES:
            errors.append(f"{prefix}: unknown outcome {record.get('outcome')!r}")
        event_id = record.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            errors.append(f"{prefix}: event_id missing")
        elif event_id in seen:
            errors.append(f"{prefix}: duplicate event_id")
        else:
            seen.add(event_id)
        stored_prev = record.get("prev_hash")
        if stored_prev != prev_hash:
            errors.append(f"{prefix}: prev_hash does not match the previous record")
        stored_hash = record.get("record_hash")
        if not _is_hash(stored_hash):
            errors.append(f"{prefix}: record_hash is not a SHA-256 hex digest")
        else:
            body = {key: value for key, value in record.items() if key != "record_hash"}
            try:
                recomputed = hash_object(body)
            except CanonicalError as exc:
                errors.append(f"{prefix}: {exc}")
                recomputed = None
            if recomputed is not None and recomputed != stored_hash:
                errors.append(f"{prefix}: record_hash does not match the record body")
            prev_hash = stored_hash
        if index == 0 and stored_prev != GENESIS_PREV_HASH:
            errors.append(f"{prefix}: first prev_hash must be the genesis value")
    return errors


def verify_log(path: str | Path) -> list[str]:
    log_file = Path(path)
    if not log_file.exists():
        return [f"log not found: {log_file}"]
    try:
        if log_file.suffix.lower() == ".json":
            data = json.loads(log_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("records"), list):
                records = data["records"]
                errors = verify_records(records)
                if data.get("record_count") != len(records):
                    errors.append("record_count does not match records")
                head = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
                if data.get("head_hash") != head:
                    errors.append("head_hash does not match the last record")
                return errors
            if isinstance(data, list):
                return verify_records(data)
            return ["JSON export must be a chain object or a list of records"]
        return verify_records(read_records(log_file))
    except (ReceiptLogError, json.JSONDecodeError, OSError) as exc:
        return [str(exc)]


def verify_drill_receipt(path: str | Path) -> list[str]:
    receipt_file = Path(path)
    try:
        data = json.loads(receipt_file.read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"cannot read drill receipt: {exc}"]
    except json.JSONDecodeError:
        return ["drill receipt is not valid JSON"]
    if not isinstance(data, dict):
        return ["drill receipt must be an object"]
    errors: list[str] = []
    required = (
        "schema_version",
        "target",
        "result",
        "stop_time",
        "last_action_time",
        "time_to_stop_ms",
        "actions_after_stop",
        "side_paths_checked",
        "side_paths_open",
        "restarted_by",
        "log_path",
        "head_hash",
        "receipt_hash",
    )
    for field in required:
        if field not in data:
            errors.append(f"drill receipt missing {field}")
    if data.get("result") not in {"pass", "fail"}:
        errors.append("drill receipt result must be pass or fail")
    body = {key: value for key, value in data.items() if key != "receipt_hash"}
    try:
        if data.get("receipt_hash") != hash_object(body):
            errors.append("drill receipt_hash does not match the receipt body")
    except CanonicalError as exc:
        errors.append(str(exc))
    log_path = data.get("log_path")
    if isinstance(log_path, str):
        candidate = Path(log_path)
        if not candidate.is_absolute():
            candidate = receipt_file.parent / candidate
        log_errors = verify_log(candidate)
        errors.extend(log_errors)
        if not log_errors:
            records = read_records(candidate)
            head = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
            if data.get("head_hash") != head:
                errors.append("drill receipt head_hash does not match the log")
    return errors
