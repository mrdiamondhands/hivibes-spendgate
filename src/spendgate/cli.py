"""Command-line interface for spendgate."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from spendgate.config import example_config, load_config
from spendgate.engine import GateError, SpendGate
from spendgate.log import log_path, receipt_chain_path, write_receipt_chain
from spendgate.verify import verify_log, verify_receipt_chain

EXIT_GO = 0
EXIT_ASK = 10
EXIT_STOP = 20
EXIT_USAGE = 2
EXIT_VERIFY_FAIL = 1


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default="spendgate.json", help="human-edited config file")
    parser.add_argument("--state-dir", default=".spendgate", help="local state and log directory")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spendgate",
        description="Local decision gate for agent spending. No payment rails.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="write a starter config and empty state")
    _add_common(init_p)
    init_p.add_argument("--force", action="store_true", help="overwrite an existing config")

    check_p = sub.add_parser("check", help="decide GO, ASK_HUMAN, or STOP before a spend")
    _add_common(check_p)
    check_p.add_argument("--agent", required=True)
    check_p.add_argument("--action", required=True)
    check_p.add_argument("--amount-minor", type=int, default=None)
    check_p.add_argument("--currency", default=None)
    check_p.add_argument("--payee", default=None)
    check_p.add_argument("--approval", default=None, help="approved hold id, works once")

    approve_p = sub.add_parser("approve", help="named human approves a held request")
    _add_common(approve_p)
    approve_p.add_argument("hold_id")
    approve_p.add_argument("--by", required=True)

    decline_p = sub.add_parser("decline", help="named human declines a held request")
    _add_common(decline_p)
    decline_p.add_argument("hold_id")
    decline_p.add_argument("--by", required=True)

    pending_p = sub.add_parser("pending", help="list holds waiting for a human")
    _add_common(pending_p)

    stop_p = sub.add_parser("stop", help="STOP spend decisions; fail closed")
    _add_common(stop_p)
    stop_p.add_argument("--by", required=True)
    stop_p.add_argument("--agent", default=None, help="stop one agent and its helpers; omit for all")

    restart_p = sub.add_parser("restart", help="owner restarts after STOP")
    _add_common(restart_p)
    restart_p.add_argument("--by", required=True)
    restart_p.add_argument("--agent", default=None)

    status_p = sub.add_parser("status", help="show caps, usage, and STOP state")
    _add_common(status_p)

    verify_p = sub.add_parser("verify", help="check the hash-chained decision log")
    verify_p.add_argument("path", nargs="?", default=None, help="decisions.jsonl or receipts.json")
    verify_p.add_argument("--state-dir", default=".spendgate")
    verify_p.add_argument("--receipts", action="store_true", help="verify the receipt-format export")

    export_p = sub.add_parser("export-receipts", help="write a receipt format v1 chain")
    _add_common(export_p)
    export_p.add_argument("--out", default=None)

    return parser


def _print(data: Any) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def _gate(args: argparse.Namespace) -> SpendGate:
    gate = SpendGate(args.config, args.state_dir)
    gate.initialize()
    return gate


def _verdict_exit(verdict: str) -> int:
    if verdict == "GO":
        return EXIT_GO
    if verdict == "ASK_HUMAN":
        return EXIT_ASK
    return EXIT_STOP


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            config_path = Path(args.config)
            if config_path.exists() and not args.force:
                print(f"config already exists: {config_path}", file=sys.stderr)
                return EXIT_USAGE
            config_path.write_text(json.dumps(example_config(), indent=2) + "\n", encoding="utf-8")
            gate = SpendGate(config_path, args.state_dir)
            gate.initialize()
            _print({"ok": True, "config": str(config_path), "state_dir": args.state_dir})
            return EXIT_GO

        if args.command == "verify":
            if args.receipts:
                path = Path(args.path) if args.path else receipt_chain_path(Path(args.state_dir))
                errors = verify_receipt_chain(path)
            else:
                path = Path(args.path) if args.path else log_path(Path(args.state_dir))
                errors = verify_log(path)
            if errors:
                _print({"result": "FAIL", "errors": errors})
                return EXIT_VERIFY_FAIL
            _print({"result": "PASS", "path": str(path)})
            return EXIT_GO

        if args.command == "export-receipts":
            config = load_config(args.config)
            chain = write_receipt_chain(Path(args.state_dir), config.tenant_id)
            out = Path(args.out) if args.out else receipt_chain_path(Path(args.state_dir))
            if args.out:
                out.write_text(json.dumps(chain, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            _print({"ok": True, "path": str(out), "receipt_count": chain["receipt_count"]})
            return EXIT_GO

        gate = _gate(args)

        if args.command == "check":
            decision = gate.check(
                agent_id=args.agent,
                action=args.action,
                amount_minor=args.amount_minor,
                currency=args.currency,
                payee=args.payee,
                approval_id=args.approval,
            )
            _print(decision.to_dict())
            return _verdict_exit(decision.verdict)

        if args.command == "approve":
            decision = gate.approve(args.hold_id, args.by)
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "decline":
            decision = gate.decline(args.hold_id, args.by)
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "pending":
            _print({"holds": gate.pending_holds()})
            return EXIT_GO

        if args.command == "stop":
            decision = gate.stop(args.by, agent_id=args.agent)
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "restart":
            decision = gate.restart(args.by, agent_id=args.agent)
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "status":
            _print(gate.status())
            return EXIT_GO

        parser.error(f"unknown command {args.command}")
        return EXIT_USAGE
    except GateError as exc:
        _print({"ok": False, "error": str(exc)})
        return EXIT_STOP
    except Exception as exc:  # fail closed for unexpected CLI errors on check-like commands
        _print({"ok": False, "error": str(exc)})
        return EXIT_STOP
