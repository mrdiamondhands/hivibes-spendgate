"""Free verifier for the spendgate decision log and receipt-format export."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from spendgate.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from spendgate.log import (
    DECISIONS,
    RECORDKEEPING_NOTE,
    SCHEMA_VERSION,
    SCOPE,
    LogError,
    read_records,
)
from spendgate.secrets import reject_sensitive_fields

HEX64 = set("0123456789abcdef")


class VerifyError(ValueError):
    """Verification failed."""


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= HEX64


def verify_records(records: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    prev_hash = GENESIS_PREV_HASH
    required = (
        "schema_version",
        "record_id",
        "timestamp",
        "decision",
        "reason_code",
        "prev_hash",
        "record_hash",
    )
    for index, record in enumerate(records):
        prefix = f"record {index}"
        if not isinstance(record, dict):
            errors.append(f"{prefix}: not an object")
            continue
        for field in required:
            if field not in record:
                errors.append(f"{prefix}: missing {field}")
        if record.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"{prefix}: schema_version must be {SCHEMA_VERSION}")
        decision = record.get("decision")
        if decision not in DECISIONS:
            errors.append(f"{prefix}: unknown decision {decision!r}")
        record_id = record.get("record_id")
        if not isinstance(record_id, str) or not record_id:
            errors.append(f"{prefix}: record_id missing")
        elif record_id in seen_ids:
            errors.append(f"{prefix}: duplicate record_id")
        else:
            seen_ids.add(record_id)
        user_fields = {
            key: record.get(key)
            for key in ("agent_id", "billing_agent_id", "action", "currency", "payee", "hold_id", "actor_id", "reason_code", "warning")
        }
        if reject_sensitive_fields(user_fields):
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
        if _is_hash(stored_prev) and index == 0 and stored_prev != GENESIS_PREV_HASH:
            errors.append(f"{prefix}: first prev_hash must be the genesis value")
    return errors


def verify_log(path: str | Path) -> list[str]:
    log_file = Path(path)
    if not log_file.exists():
        return [f"log not found: {log_file}"]
    try:
        records = read_records(log_file)
    except LogError as exc:
        return [str(exc)]
    return verify_records(records)


def verify_receipt_chain(path: str | Path) -> list[str]:
    chain_file = Path(path)
    try:
        data = json.loads(chain_file.read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"cannot read receipt chain: {exc}"]
    except json.JSONDecodeError:
        return ["receipt chain is not valid JSON"]
    if not isinstance(data, dict):
        return ["receipt chain must be an object"]
    errors: list[str] = []
    receipts = data.get("receipts")
    if not isinstance(receipts, list):
        return ["receipt chain receipts must be an array"]
    if data.get("schema_version") != "1.0":
        errors.append("receipt chain schema_version must be 1.0")
    if data.get("receipt_count") != len(receipts):
        errors.append("receipt_count does not match receipts")
    tenant_id = data.get("tenant_id")
    prev_hash = GENESIS_PREV_HASH
    for index, receipt in enumerate(receipts):
        prefix = f"receipt {index}"
        if not isinstance(receipt, dict):
            errors.append(f"{prefix}: not an object")
            continue
        if receipt.get("tenant_id") != tenant_id:
            errors.append(f"{prefix}: tenant_id mismatch")
        if receipt.get("sequence") != index:
            errors.append(f"{prefix}: sequence mismatch")
        if receipt.get("prev_hash") != prev_hash:
            errors.append(f"{prefix}: prev_hash mismatch")
        if receipt.get("recordkeeping_note") != RECORDKEEPING_NOTE:
            errors.append(f"{prefix}: recordkeeping_note mismatch")
        if receipt.get("scope") != SCOPE:
            errors.append(f"{prefix}: scope mismatch")
        payload = receipt.get("payload")
        if not isinstance(payload, dict):
            errors.append(f"{prefix}: payload must be an object")
        else:
            try:
                if receipt.get("payload_sha256") != hash_object(payload):
                    errors.append(f"{prefix}: payload_sha256 mismatch")
            except CanonicalError as exc:
                errors.append(f"{prefix}: {exc}")
        body = {key: value for key, value in receipt.items() if key != "receipt_hash"}
        try:
            recomputed = hash_object(body)
        except CanonicalError as exc:
            errors.append(f"{prefix}: {exc}")
            recomputed = None
        stored = receipt.get("receipt_hash")
        if recomputed is not None and stored != recomputed:
            errors.append(f"{prefix}: receipt_hash mismatch")
        if _is_hash(stored):
            prev_hash = stored
    if receipts:
        if data.get("head_hash") != receipts[-1].get("receipt_hash"):
            errors.append("head_hash does not match the last receipt")
    elif data.get("head_hash") != GENESIS_PREV_HASH:
        errors.append("empty chain head_hash must be the genesis value")
    return errors
