"""Verify a dispute case chain and exported case file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dispute_case_file.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from dispute_case_file.casefile import APPEAL_STATUSES, SCHEMA_VERSION, CaseError, read_records
from dispute_case_file.secrets import reject_sensitive

HEX64 = set("0123456789abcdef")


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
        for field in ("schema_version", "record_id", "record_type", "timestamp", "prev_hash", "record_hash"):
            if field not in record:
                errors.append(f"{prefix}: missing {field}")
        if record.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"{prefix}: schema_version must be {SCHEMA_VERSION}")
        record_id = record.get("record_id")
        if not isinstance(record_id, str) or not record_id:
            errors.append(f"{prefix}: record_id missing")
        elif record_id in seen:
            errors.append(f"{prefix}: duplicate record_id")
        else:
            seen.add(record_id)
        if reject_sensitive(record):
            errors.append(f"{prefix}: secret, card number, or ID-document marker present")
        if record.get("appeal_status") not in (None, *APPEAL_STATUSES):
            errors.append(f"{prefix}: appeal_status is not an override-log value")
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
        if index == 0 and record.get("record_type") != "case_opened":
            errors.append(f"{prefix}: first record must open the case")
    return errors


def verify_case_dir(case_dir: str | Path) -> list[str]:
    path = Path(case_dir) / "case.jsonl"
    if not path.exists():
        return [f"case log not found: {path}"]
    try:
        return verify_records(read_records(path))
    except CaseError as exc:
        return [str(exc)]


def verify_export(path: str | Path) -> list[str]:
    export_file = Path(path)
    try:
        data = json.loads(export_file.read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"cannot read export: {exc}"]
    except json.JSONDecodeError:
        return ["export is not valid JSON"]
    if not isinstance(data, dict):
        return ["export must be an object"]
    errors: list[str] = []
    records = data.get("records")
    if not isinstance(records, list):
        return ["export records must be an array"]
    errors.extend(verify_records(records))
    if data.get("record_count") != len(records):
        errors.append("record_count does not match records")
    head = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
    if data.get("head_hash") != head:
        errors.append("head_hash does not match the last record")
    if data.get("appeal_status") not in APPEAL_STATUSES:
        errors.append("appeal_status is not an override-log value")
    body = {key: value for key, value in data.items() if key != "case_hash"}
    try:
        if data.get("case_hash") != hash_object(body):
            errors.append("case_hash does not match the export body")
    except CanonicalError as exc:
        errors.append(str(exc))
    timeline = data.get("timeline")
    if isinstance(timeline, list):
        stamps = [item.get("evidence_timestamp") for item in timeline if isinstance(item, dict)]
        if stamps != sorted(stamps):
            errors.append("timeline is not sorted by evidence timestamp")
    return errors
