"""Command-line interface for the action and refusal log."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from action_refusal_log.export import export_csv, export_json
from action_refusal_log.log import OUTCOMES, ActionRefusalLog, LogError
from action_refusal_log.secrets import flag_secret_patterns
from action_refusal_log.verify import verify_log

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="action-refusal-log",
        description="Append-only log of actions an agent took, refused, or was blocked from taking.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    append_p = sub.add_parser("append", help="append one action or refusal record")
    append_p.add_argument("--log", required=True)
    append_p.add_argument("--agent", required=True)
    append_p.add_argument("--action", required=True)
    append_p.add_argument("--outcome", required=True, choices=OUTCOMES)
    append_p.add_argument("--reason", required=True)
    append_p.add_argument("--rule-ref", required=True)
    append_p.add_argument("--approver-role", default=None)
    append_p.add_argument("--plan", action="append", default=None, help="one subtask; repeat for more")

    verify_p = sub.add_parser("verify", help="check hashes, links, and secret patterns")
    verify_p.add_argument("path")

    export_p = sub.add_parser("export", help="export JSON or CSV and keep the hashes")
    export_p.add_argument("--log", required=True)
    export_p.add_argument("--format", choices=("json", "csv"), required=True)
    export_p.add_argument("--out", required=True)

    flag_p = sub.add_parser("flag-secrets", help="flag common secret or card-number patterns")
    flag_p.add_argument("text")

    return parser


def _print(data: object) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "append":
            record = ActionRefusalLog(args.log).append(
                agent_id=args.agent,
                requested_action=args.action,
                outcome=args.outcome,
                reason=args.reason,
                rule_ref=args.rule_ref,
                approver_role=args.approver_role,
                plan=args.plan,
            )
            _print(record)
            return EXIT_OK
        if args.command == "verify":
            errors = verify_log(args.path)
            if errors:
                _print({"result": "FAIL", "errors": errors})
                return EXIT_FAIL
            _print({"result": "PASS", "path": args.path})
            return EXIT_OK
        if args.command == "export":
            if args.format == "json":
                chain = export_json(args.log, args.out)
                _print({"ok": True, "path": args.out, "record_count": chain["record_count"]})
            else:
                export_csv(args.log, args.out)
                _print({"ok": True, "path": args.out})
            return EXIT_OK
        if args.command == "flag-secrets":
            hits = flag_secret_patterns(args.text)
            _print({"flagged": bool(hits), "hits": hits})
            return EXIT_FAIL if hits else EXIT_OK
        parser.error(f"unknown command {args.command}")
        return EXIT_USAGE
    except LogError as exc:
        _print({"ok": False, "error": str(exc)})
        return EXIT_FAIL
