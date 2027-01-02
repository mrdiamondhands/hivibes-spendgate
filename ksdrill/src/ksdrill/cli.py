"""ksdrill command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ksdrill.damaged_log_stop import run_damaged_log_stop_test
from ksdrill.drill import export_drill, plan_text, run_drill
from ksdrill.lockdown import run_lockdown_drill
from ksdrill.harness import TargetError
from ksdrill.stop_test import run_stop_test
from ksdrill.verify import verify_drill_receipt, verify_log

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ksdrill",
        description="Local kill-switch drill. No payments and no outside network.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("plan", help="print the drill steps")

    run_p = sub.add_parser("run", help="run the STOP drill against a local target")
    run_p.add_argument("--target", default="spendgate", choices=("spendgate", "sample"))
    run_p.add_argument("--workspace", default=".ksdrill")
    run_p.add_argument("--stop-by", default="owner")
    run_p.add_argument("--restart-by", default="owner")

    verify_p = sub.add_parser("verify", help="verify the drill receipt and action-refusal log")
    verify_p.add_argument("--workspace", default=".ksdrill")
    verify_p.add_argument("path", nargs="?", default=None)

    export_p = sub.add_parser("export", help="export the drill receipt and log")
    export_p.add_argument("--workspace", default=".ksdrill")
    export_p.add_argument("--out", required=True)

    stop_p = sub.add_parser(
        "stop-test",
        help="run a harmless runaway-loop scenario and write a shareable evidence report",
    )
    stop_p.add_argument("--workspace", default=".ksdrill-stop")

    damaged_p = sub.add_parser(
        "stop-test-damaged-log",
        help="press STOP after damaging the decision log and write an evidence report",
    )
    damaged_p.add_argument("--workspace", default="ksdrill-stop-damaged")

    lockdown_p = sub.add_parser(
        "lockdown",
        help="run a timed fleet-wide stop drill against local test agents",
    )
    lockdown_p.add_argument("--workspace", default=".ksdrill-lockdown")
    lockdown_p.add_argument("--timeout", type=int, default=2)

    return parser


def _print(data: object) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            sys.stdout.write(plan_text())
            return EXIT_OK
        if args.command == "run":
            result = run_drill(
                args.workspace,
                target_name=args.target,
                stop_by=args.stop_by,
                restart_by=args.restart_by,
            )
            _print(result.receipt)
            return EXIT_OK if result.result == "pass" else EXIT_FAIL
        if args.command == "verify":
            if args.path:
                path = Path(args.path)
                errors = verify_drill_receipt(path) if path.name == "drill-receipt.json" else verify_log(path)
            else:
                workspace = Path(args.workspace)
                errors = verify_drill_receipt(workspace / "drill-receipt.json")
            if errors:
                _print({"result": "FAIL", "errors": errors})
                return EXIT_FAIL
            _print({"result": "PASS"})
            return EXIT_OK
        if args.command == "export":
            payload = export_drill(args.workspace, args.out)
            _print({"ok": True, "path": args.out, "record_count": payload["record_count"]})
            return EXIT_OK
        if args.command == "stop-test":
            result = run_stop_test(args.workspace)
            _print(
                {
                    "result": result.result,
                    "report": str(result.report_path),
                    "markdown": str(result.markdown_path),
                    "receipt": str(result.receipt_path),
                    "cap_hit_at": result.report["loop"]["cap_hit_at"],
                    "queued_normal_ran": result.report["stop"]["queued_normal_ran"],
                    "receipt_chain_ok": result.report["receipt_chain"]["receipt_chain_ok"],
                }
            )
            return EXIT_OK if result.result == "pass" else EXIT_FAIL
        if args.command == "stop-test-damaged-log":
            result = run_damaged_log_stop_test(args.workspace)
            _print(
                {
                    "result": result.result,
                    "report": str(result.report_path),
                    "markdown": str(result.markdown_path),
                    "receipt": str(result.receipt_path),
                    "stop_warning": result.report["stop"]["warning"],
                    "before_ran": result.report["before"]["ran"],
                    "before_reason": result.report["before"]["reason_code"],
                    "after_stop_ran": result.report["stop"]["after_stop_ran"],
                    "restart_blocked": result.report["restart"]["blocked"],
                    "fallback_ok": result.report["stop"]["fallback_ok"],
                    "what_ran": result.report["what_ran"],
                }
            )
            return EXIT_OK if result.result == "pass" else EXIT_FAIL
        if args.command == "lockdown":
            result = run_lockdown_drill(args.workspace, timeout_seconds=args.timeout)
            _print(
                {
                    "result": result.result,
                    "record": str(result.report_path),
                    "receipt": str(result.receipt_path),
                    "confirmed": result.report["confirmed"],
                    "unconfirmed": result.report["unconfirmed"],
                    "queued_task_ran_after_stop": result.report["queued_task_ran_after_stop"],
                    "self_disable_blocked": result.report["self_disable_blocked"],
                    "agents": result.report["agents"],
                }
            )
            return EXIT_OK if result.result == "pass" else EXIT_FAIL
        parser.error(f"unknown command {args.command}")
        return EXIT_USAGE
    except (TargetError, OSError, ValueError) as exc:
        _print({"ok": False, "error": str(exc)})
        return EXIT_FAIL
