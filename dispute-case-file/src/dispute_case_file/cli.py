"""CLI for the dispute case file. The tool never decides or suggests an outcome."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dispute_case_file.casefile import APPEAL_STATUSES, DISCLAIMER, FINDING_FIELDS, CaseError, CaseFile
from dispute_case_file.verify import verify_case_dir, verify_export

EXIT_OK = 0
EXIT_FAIL = 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dcf",
        description=DISCLAIMER,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    open_p = sub.add_parser("open", help="open a case file")
    open_p.add_argument("--case-dir", required=True)
    open_p.add_argument("--complainant-role", required=True)
    open_p.add_argument("--respondent-role", required=True)
    open_p.add_argument("--dispute", required=True)
    open_p.add_argument("--urgent", action="store_true")
    open_p.add_argument("--complainant-name", default=None)
    open_p.add_argument("--respondent-name", default=None)
    open_p.add_argument("--party-agrees-to-name", action="store_true")

    evidence_p = sub.add_parser("add-evidence", help="attach evidence by SHA-256 hash")
    evidence_p.add_argument("--case-dir", required=True)
    evidence_p.add_argument("--source", required=True, choices=("spendgate", "action-refusal-log", "ksdrill", "other"))
    evidence_p.add_argument("--hash", required=True)
    evidence_p.add_argument("--file", default=None)
    evidence_p.add_argument("--timestamp", default=None)
    evidence_p.add_argument("--note", default=None)

    timeline_p = sub.add_parser("timeline", help="print evidence sorted by timestamp")
    timeline_p.add_argument("--case-dir", required=True)

    finding_p = sub.add_parser("finding", help="record a finding typed by a named human")
    finding_p.add_argument("--case-dir", required=True)
    for field in FINDING_FIELDS:
        finding_p.add_argument("--" + field.replace("_", "-"), required=False, default=None)
    decide_p = sub.add_parser("decide", help="alias for finding; still records only what a human typed")
    decide_p.add_argument("--case-dir", required=True)
    for field in FINDING_FIELDS:
        decide_p.add_argument("--" + field.replace("_", "-"), required=False, default=None)

    appeal_p = sub.add_parser("appeal", help="record one appeal step")
    appeal_p.add_argument("--case-dir", required=True)
    appeal_p.add_argument("--step", required=True, choices=("client", "named_human_final_say", "counsel_or_arbitration"))
    appeal_p.add_argument("--by-role", required=True)
    appeal_p.add_argument("--status", required=True, choices=APPEAL_STATUSES)
    appeal_p.add_argument("--note", required=True)

    timing_p = sub.add_parser("timing", help="show the 72-hour or 24-hour written-finding target")
    timing_p.add_argument("--case-dir", required=True)

    correct_p = sub.add_parser("correct", help="append a correction; the original record stays unchanged")
    correct_p.add_argument("--case-dir", required=True)
    correct_p.add_argument("--record-id", required=True)
    correct_p.add_argument("--note", required=True)

    verify_p = sub.add_parser("verify", help="verify the case chain or an export")
    verify_p.add_argument("--case-dir", default=None)
    verify_p.add_argument("path", nargs="?", default=None)

    export_p = sub.add_parser("export", help="export the assembled case file")
    export_p.add_argument("--case-dir", required=True)
    export_p.add_argument("--out", required=True)

    return parser


def _print(data: object) -> None:
    if isinstance(data, dict):
        payload = dict(data)
        payload["disclaimer"] = DISCLAIMER
        data = payload
    json.dump(data, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    sys.stdout.write(DISCLAIMER + "\n")


def _finding_fields(args: argparse.Namespace) -> dict[str, str | None]:
    return {field: getattr(args, field) for field in FINDING_FIELDS}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "open":
            record = CaseFile(args.case_dir).open_case(
                complainant_role=args.complainant_role,
                respondent_role=args.respondent_role,
                dispute=args.dispute,
                urgent=args.urgent,
                complainant_name=args.complainant_name,
                respondent_name=args.respondent_name,
                party_agrees_to_name=args.party_agrees_to_name,
            )
            _print(record)
            return EXIT_OK
        if args.command == "add-evidence":
            record = CaseFile(args.case_dir).add_evidence(
                source=args.source,
                evidence_hash=args.hash,
                file_path=args.file,
                timestamp=args.timestamp,
                note=args.note,
            )
            _print(record)
            return EXIT_OK
        if args.command == "timeline":
            _print({"timeline": CaseFile(args.case_dir).timeline()})
            return EXIT_OK
        if args.command in {"finding", "decide"}:
            record = CaseFile(args.case_dir).record_finding(_finding_fields(args))
            _print(record)
            return EXIT_OK
        if args.command == "appeal":
            record = CaseFile(args.case_dir).record_appeal(
                step=args.step,
                by_role=args.by_role,
                appeal_status=args.status,
                note=args.note,
            )
            _print(record)
            return EXIT_OK
        if args.command == "timing":
            _print(CaseFile(args.case_dir).timing())
            return EXIT_OK
        if args.command == "correct":
            record = CaseFile(args.case_dir).record_correction(
                record_id=args.record_id,
                note=args.note,
            )
            _print(record)
            return EXIT_OK
        if args.command == "verify":
            if args.path:
                errors = verify_export(args.path)
            elif args.case_dir:
                errors = verify_case_dir(args.case_dir)
            else:
                raise CaseError("verify needs --case-dir or an export path")
            if errors:
                _print({"result": "FAIL", "errors": errors})
                return EXIT_FAIL
            _print({"result": "PASS"})
            return EXIT_OK
        if args.command == "export":
            case = CaseFile(args.case_dir).export_case()
            Path(args.out).write_text(json.dumps(case, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            _print({"ok": True, "path": args.out, "case_id": case["case_id"]})
            return EXIT_OK
        parser.error(f"unknown command {args.command}")
        return EXIT_FAIL
    except CaseError as exc:
        _print({"ok": False, "error": str(exc)})
        return EXIT_FAIL
