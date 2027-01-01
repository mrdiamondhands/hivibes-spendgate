"""Free verifier for the action and refusal log."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from action_refusal_log.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from action_refusal_log.log import OUTCOMES, SCHEMA_VERSION, LogError, read_records
from action_refusal_log.secrets import flag_secret_patterns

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
    seen_ids: set[str] = set()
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
        elif event_id in seen_ids:
            errors.append(f"{prefix}: duplicate event_id")
        else:
            seen_ids.add(event_id)
        user_fields = {
            key: record.get(key)
            for key in (
                "agent_id",
                "requested_action",
                "reason",
                "rule_ref",
                "approver_role",
                "plan",
            )
        }
        secret_hits = flag_secret_patterns(user_fields)
        if secret_hits:
            errors.append(f"{prefix}: secret or card number present")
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
            prev_hash = stored_hash if _is_hash(stored_hash) else prev_hash
        if index == 0 and stored_prev != GENESIS_PREV_HASH:
            errors.append(f"{prefix}: first prev_hash must be the genesis value")
    return errors


def _records_from_json(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("records"), list):
        return data["records"]
    if isinstance(data, dict) and "event_id" in data:
        return [data]
    raise LogError("JSON export must be a record, a list of records, or a chain object")


def load_any(path: str | Path) -> list[dict[str, Any]]:
    log_file = Path(path)
    if not log_file.exists():
        raise LogError(f"log not found: {log_file}")
    suffix = log_file.suffix.lower()
    if suffix == ".csv":
        return _records_from_csv(log_file)
    if suffix == ".json":
        try:
            data = json.loads(log_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise LogError("JSON export is not valid JSON") from exc
        return _records_from_json(data)
    return read_records(log_file)


def _records_from_csv(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            record: dict[str, Any] = dict(row)
            plan_raw = record.get("plan")
            if plan_raw in (None, "", "null"):
                record["plan"] = None
            else:
                record["plan"] = json.loads(plan_raw)
            if record.get("approver_role") in ("", "null"):
                record["approver_role"] = None
            records.append(record)
    return records


def verify_log(path: str | Path) -> list[str]:
    try:
        records = load_any(path)
    except (LogError, json.JSONDecodeError, csv.Error) as exc:
        return [str(exc)]
    errors = verify_records(records)
    path_obj = Path(path)
    if path_obj.suffix.lower() == ".json":
        try:
            data = json.loads(path_obj.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return errors
        if isinstance(data, dict) and "records" in data:
            if data.get("record_count") != len(records):
                errors.append("record_count does not match records")
            head = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
            if data.get("head_hash") != head:
                errors.append("head_hash does not match the last record")
    return errors
