"""Append-only dispute case file. The tool never decides or suggests an outcome."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from dispute_case_file.canonical import GENESIS_PREV_HASH, CanonicalError, hash_object
from dispute_case_file.secrets import reject_sensitive

SCHEMA_VERSION = "0.1"
APPEAL_STATUSES = ("none", "requested", "under_review", "upheld", "overturned", "withdrawn")
APPEAL_STEPS = ("client", "named_human_final_say", "counsel_or_arbitration")
EVIDENCE_SOURCES = ("spendgate", "action-refusal-log", "ksdrill", "other")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
FINDING_FIELDS = (
    "what_happened",
    "agent_and_version",
    "control_failed",
    "who_approved_what",
    "money_or_data_affected",
    "fix",
    "who_pays",
    "retest_date",
    "reviewer_role",
    "finding_date",
)
DISCLAIMER = (
    "Not legal advice. Not arbitration. This tool makes no rulings. "
    "A named human records any finding."
)

Clock = Callable[[], datetime]


class CaseError(ValueError):
    """Case file command refused."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_ts(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def case_log_path(case_dir: Path) -> Path:
    return case_dir / "case.jsonl"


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
            raise CaseError(f"case line {line_number} is not valid JSON") from exc
        if not isinstance(record, dict):
            raise CaseError(f"case line {line_number} is not an object")
        records.append(record)
    return records


def _append(path: Path, fields: dict[str, Any]) -> dict[str, Any]:
    if reject_sensitive(fields):
        raise CaseError("refusing to store a secret, card number, or ID-document marker")
    records = read_records(path)
    record = dict(fields)
    record["schema_version"] = SCHEMA_VERSION
    record["prev_hash"] = records[-1]["record_hash"] if records else GENESIS_PREV_HASH
    try:
        record["record_hash"] = hash_object({key: value for key, value in record.items() if key != "record_hash"})
    except CanonicalError as exc:
        raise CaseError(str(exc)) from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return record


def _hashes_in_obj(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"record_hash", "receipt_hash", "head_hash"} and isinstance(item, str) and HASH_RE.match(item):
                found.add(item)
            found.update(_hashes_in_obj(item))
    elif isinstance(value, list):
        for item in value:
            found.update(_hashes_in_obj(item))
    return found


def hashes_in_file(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    found: set[str] = set()
    stripped = text.strip()
    if not stripped:
        return found
    if path.suffix.lower() == ".jsonl" or "\n" in stripped:
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                found.update(_hashes_in_obj(json.loads(line)))
            except json.JSONDecodeError:
                continue
    try:
        found.update(_hashes_in_obj(json.loads(text)))
    except json.JSONDecodeError:
        pass
    return found


def evidence_timestamp(path: Path, evidence_hash: str) -> str | None:
    text = path.read_text(encoding="utf-8")
    candidates: list[Any] = []
    try:
        candidates.append(json.loads(text))
    except json.JSONDecodeError:
        pass
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            candidates.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    def walk(value: Any) -> str | None:
        if isinstance(value, dict):
            hashes = {value.get("record_hash"), value.get("receipt_hash")}
            if evidence_hash in hashes:
                for key in ("timestamp", "recorded_at", "stop_time", "opened_at"):
                    stamp = value.get(key)
                    if isinstance(stamp, str):
                        return stamp
            for item in value.values():
                found = walk(item)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = walk(item)
                if found:
                    return found
        return None

    for candidate in candidates:
        found = walk(candidate)
        if found:
            return found
    return None


def evidence_plan(path: Path, evidence_hash: str) -> list[str] | None:
    text = path.read_text(encoding="utf-8")
    blobs: list[Any] = []
    try:
        blobs.append(json.loads(text))
    except json.JSONDecodeError:
        pass
    for line in text.splitlines():
        if line.strip():
            try:
                blobs.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    def walk(value: Any) -> list[str] | None:
        if isinstance(value, dict):
            if evidence_hash in {value.get("record_hash"), value.get("receipt_hash")}:
                plan = value.get("plan")
                if isinstance(plan, list) and all(isinstance(item, str) for item in plan):
                    return plan
            for item in value.values():
                found = walk(item)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = walk(item)
                if found:
                    return found
        return None

    for blob in blobs:
        found = walk(blob)
        if found:
            return found
    return None


class CaseFile:
    """One dispute case. Originals are never edited; corrections are appended."""

    def __init__(self, case_dir: str | Path, clock: Clock | None = None) -> None:
        self.case_dir = Path(case_dir)
        self.path = case_log_path(self.case_dir)
        self.clock = clock or utc_now

    def records(self) -> list[dict[str, Any]]:
        return read_records(self.path)

    def open_case(
        self,
        *,
        complainant_role: str,
        respondent_role: str,
        dispute: str,
        urgent: bool = False,
        complainant_name: str | None = None,
        respondent_name: str | None = None,
        party_agrees_to_name: bool = False,
        case_id: str | None = None,
    ) -> dict[str, Any]:
        if self.path.exists() and read_records(self.path):
            raise CaseError("case already opened; corrections must be appended")
        if not complainant_role or not respondent_role or not dispute:
            raise CaseError("complainant role, respondent role, and dispute text are required")
        if (complainant_name or respondent_name) and not party_agrees_to_name:
            raise CaseError("personal names are stored only when the party agrees")
        opened_at = format_ts(self.clock())
        due = self.clock() + timedelta(hours=24 if urgent else 72)
        return _append(
            self.path,
            {
                "record_id": "rec_" + uuid.uuid4().hex[:16],
                "record_type": "case_opened",
                "timestamp": opened_at,
                "case_id": case_id or ("case_" + uuid.uuid4().hex[:12]),
                "opened_at": opened_at,
                "urgent": urgent,
                "finding_due_at": format_ts(due),
                "finding_target_hours": 24 if urgent else 72,
                "complainant_role": complainant_role,
                "respondent_role": respondent_role,
                "complainant_name": complainant_name,
                "respondent_name": respondent_name,
                "dispute": dispute,
                "appeal_status": "none",
            },
        )

    def add_evidence(
        self,
        *,
        source: str,
        evidence_hash: str,
        file_path: str | Path | None = None,
        timestamp: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        self._require_open()
        if source not in EVIDENCE_SOURCES:
            raise CaseError("evidence source must be spendgate, action-refusal-log, ksdrill, or other")
        if not HASH_RE.match(evidence_hash or ""):
            raise CaseError("evidence hash is missing or not a SHA-256 hex digest")
        plan = None
        stamp = timestamp
        if file_path is not None:
            path = Path(file_path)
            if not path.exists():
                raise CaseError("evidence file not found")
            if evidence_hash not in hashes_in_file(path):
                raise CaseError("evidence hash does not match the source file")
            stamp = stamp or evidence_timestamp(path, evidence_hash)
            plan = evidence_plan(path, evidence_hash)
        if not stamp:
            raise CaseError("evidence timestamp is required when the source file does not provide one")
        return _append(
            self.path,
            {
                "record_id": "rec_" + uuid.uuid4().hex[:16],
                "record_type": "evidence_attached",
                "timestamp": format_ts(self.clock()),
                "source": source,
                "evidence_hash": evidence_hash,
                "evidence_timestamp": stamp,
                "plan": plan,
                "note": note,
            },
        )

    def timeline(self) -> list[dict[str, Any]]:
        items = []
        for record in self.records():
            if record.get("record_type") != "evidence_attached":
                continue
            items.append(
                {
                    "evidence_timestamp": record.get("evidence_timestamp"),
                    "source": record.get("source"),
                    "evidence_hash": record.get("evidence_hash"),
                    "plan": record.get("plan"),
                }
            )
        items.sort(key=lambda item: (item.get("evidence_timestamp") or "", item.get("evidence_hash") or ""))
        return items

    def record_finding(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Store a finding typed by a named human. This method does not choose the finding."""
        self._require_open()
        missing = [name for name in FINDING_FIELDS if not fields.get(name)]
        if missing:
            raise CaseError("finding is missing fields a named human must enter: " + ", ".join(missing))
        if not str(fields.get("reviewer_role") or "").strip():
            raise CaseError("a finding requires a reviewer role")
        payload = {name: fields[name] for name in FINDING_FIELDS}
        payload.update(
            {
                "record_id": "rec_" + uuid.uuid4().hex[:16],
                "record_type": "finding_recorded",
                "timestamp": format_ts(self.clock()),
                "recorded_by_role": fields["reviewer_role"],
            }
        )
        return _append(self.path, payload)

    def record_appeal(
        self,
        *,
        step: str,
        by_role: str,
        appeal_status: str,
        note: str,
    ) -> dict[str, Any]:
        self._require_open()
        if step not in APPEAL_STEPS:
            raise CaseError("appeal step must be client, named_human_final_say, or counsel_or_arbitration")
        if appeal_status not in APPEAL_STATUSES or appeal_status == "none":
            raise CaseError("appeal status must be an override-log appeal_status other than none")
        if not by_role or not note:
            raise CaseError("appeal step requires a role and a note")
        done = [record.get("appeal_step") for record in self.records() if record.get("record_type") == "appeal_step"]
        expected = APPEAL_STEPS[len(done)] if len(done) < len(APPEAL_STEPS) else None
        if expected != step:
            raise CaseError(f"next appeal step must be {expected}")
        return _append(
            self.path,
            {
                "record_id": "rec_" + uuid.uuid4().hex[:16],
                "record_type": "appeal_step",
                "timestamp": format_ts(self.clock()),
                "appeal_step": step,
                "by_role": by_role,
                "appeal_status": appeal_status,
                "note": note,
            },
        )

    def record_correction(self, *, record_id: str, note: str) -> dict[str, Any]:
        """Append a correction. The original record is never edited."""
        self._require_open()
        if not record_id or not note:
            raise CaseError("a correction requires the original record id and a note")
        known = {record.get("record_id") for record in self.records()}
        if record_id not in known:
            raise CaseError("correction must name an existing record id")
        return _append(
            self.path,
            {
                "record_id": "rec_" + uuid.uuid4().hex[:16],
                "record_type": "correction_recorded",
                "timestamp": format_ts(self.clock()),
                "corrects_record_id": record_id,
                "note": note,
            },
        )

    def timing(self) -> dict[str, Any]:
        opened = self._opened()
        finding = self._latest("finding_recorded")
        now = self.clock()
        due = parse_ts(opened["finding_due_at"])
        recorded_at = finding.get("timestamp") if finding else None
        overdue = finding is None and now > due
        late = False
        if finding and recorded_at:
            late = parse_ts(recorded_at) > due
        remaining = int((due - now).total_seconds())
        return {
            "case_id": opened["case_id"],
            "opened_at": opened["opened_at"],
            "urgent": opened["urgent"],
            "finding_target_hours": opened["finding_target_hours"],
            "finding_due_at": opened["finding_due_at"],
            "finding_recorded_at": recorded_at,
            "seconds_remaining": remaining,
            "overdue": overdue,
            "finding_late": late,
            "disclaimer": DISCLAIMER,
        }

    def export_case(self) -> dict[str, Any]:
        opened = self._opened()
        records = self.records()
        finding = self._latest("finding_recorded")
        appeals = [record for record in records if record.get("record_type") == "appeal_step"]
        status = appeals[-1]["appeal_status"] if appeals else opened.get("appeal_status", "none")
        plans = [record.get("plan") for record in records if record.get("plan")]
        case = {
            "schema_version": SCHEMA_VERSION,
            "case_id": opened["case_id"],
            "opened_at": opened["opened_at"],
            "urgent": opened["urgent"],
            "finding_due_at": opened["finding_due_at"],
            "finding_target_hours": opened["finding_target_hours"],
            "parties": {
                "complainant_role": opened["complainant_role"],
                "respondent_role": opened["respondent_role"],
                "complainant_name": opened.get("complainant_name"),
                "respondent_name": opened.get("respondent_name"),
            },
            "dispute": opened["dispute"],
            "evidence": [
                {
                    "source": record["source"],
                    "evidence_hash": record["evidence_hash"],
                    "evidence_timestamp": record["evidence_timestamp"],
                    "plan": record.get("plan"),
                    "note": record.get("note"),
                }
                for record in records
                if record.get("record_type") == "evidence_attached"
            ],
            "timeline": self.timeline(),
            "agent_plan": plans[-1] if plans else None,
            "appeal_status": status,
            "finding": (
                {name: finding.get(name) for name in FINDING_FIELDS} if finding else None
            ),
            "appeals": [
                {
                    "appeal_step": record["appeal_step"],
                    "by_role": record["by_role"],
                    "appeal_status": record["appeal_status"],
                    "note": record["note"],
                    "timestamp": record["timestamp"],
                }
                for record in appeals
            ],
            "records": records,
            "record_count": len(records),
            "head_hash": records[-1]["record_hash"] if records else GENESIS_PREV_HASH,
            "disclaimer": DISCLAIMER,
        }
        case["case_hash"] = hash_object({key: value for key, value in case.items() if key != "case_hash"})
        return case

    def _require_open(self) -> None:
        if not self.records():
            raise CaseError("case is not open")

    def _opened(self) -> dict[str, Any]:
        opened = self._latest("case_opened")
        if opened is None:
            raise CaseError("case is not open")
        return opened

    def _latest(self, record_type: str) -> dict[str, Any] | None:
        found = None
        for record in self.records():
            if record.get("record_type") == record_type:
                found = record
        return found
