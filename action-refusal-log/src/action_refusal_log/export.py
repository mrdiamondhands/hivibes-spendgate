"""Export the action and refusal log as JSON or CSV without changing hashes."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from action_refusal_log.canonical import GENESIS_PREV_HASH
from action_refusal_log.log import SCHEMA_VERSION, read_records

CSV_FIELDS = (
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


def chain_object(records: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "record_count": len(records),
        "head_hash": records[-1]["record_hash"] if records else GENESIS_PREV_HASH,
        "records": records,
    }


def export_json(log_path: str | Path, out_path: str | Path) -> dict[str, Any]:
    records = read_records(Path(log_path))
    chain = chain_object(records)
    Path(out_path).write_text(json.dumps(chain, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return chain


def export_csv(log_path: str | Path, out_path: str | Path) -> None:
    records = read_records(Path(log_path))
    with Path(out_path).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for record in records:
            row = {field: record.get(field) for field in CSV_FIELDS}
            if row["plan"] is None:
                row["plan"] = ""
            else:
                row["plan"] = json.dumps(row["plan"], separators=(",", ":"), ensure_ascii=False)
            if row["approver_role"] is None:
                row["approver_role"] = ""
            writer.writerow(row)
