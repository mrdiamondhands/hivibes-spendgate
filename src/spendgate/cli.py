"""Command-line interface for spendgate."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from spendgate.config import example_config, load_config
from spendgate.engine import GateError, SpendGate
from spendgate.identity import hash_token, new_token
from spendgate.log import log_path, receipt_chain_path, stop_fallback_path, write_receipt_chain
from spendgate.verify import verify_log, verify_receipt_chain

EXIT_GO = 0
EXIT_ASK = 10
EXIT_STOP = 20
EXIT_USAGE = 2
EXIT_VERIFY_FAIL = 1
EXIT_STOP_LOG_DAMAGED = 21
EXIT_FLEET_UNCONFIRMED = 22

TOKEN_FILE = "identity-tokens.json"


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default="spendgate.json", help="human-edited config file")
    parser.add_argument("--state-dir", default=".spendgate", help="local state and log directory")


def _add_identity(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--token", default=None, help="identity token; sender name alone is not trusted")
    parser.add_argument(
        "--claimed-origin",
        default=None,
        help="ignored label such as internal or external; never grants trust",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spendgate",
        description="Safety harness for agent tool calls: caps, allowlists, identity, and STOP.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="write a starter config and empty state")
    _add_common(init_p)
    init_p.add_argument("--force", action="store_true", help="overwrite an existing config")

    check_p = sub.add_parser("check", help="decide GO, ASK_HUMAN, or STOP before a spend")
    _add_common(check_p)
    _add_identity(check_p)
    check_p.add_argument("--agent", required=True)
    check_p.add_argument("--action", required=True)
    check_p.add_argument("--amount-minor", type=int, default=None)
    check_p.add_argument("--currency", default=None)
    check_p.add_argument("--payee", default=None)
    check_p.add_argument("--approval", default=None, help="approved hold id, works once")
    check_p.add_argument("--location", default=None)
    check_p.add_argument("--client", default=None)
    check_p.add_argument("--urgent", action="store_true")
    check_p.add_argument("--session", default=None)

    approve_p = sub.add_parser("approve", help="named human approves a held request")
    _add_common(approve_p)
    _add_identity(approve_p)
    approve_p.add_argument("hold_id")
    approve_p.add_argument("--by", required=True)

    decline_p = sub.add_parser("decline", help="named human declines a held request")
    _add_common(decline_p)
    _add_identity(decline_p)
    decline_p.add_argument("hold_id")
    decline_p.add_argument("--by", required=True)

    pending_p = sub.add_parser("pending", help="list holds waiting for a human")
    _add_common(pending_p)

    stop_p = sub.add_parser("stop", help="STOP the agent and queued work; fail closed")
    _add_common(stop_p)
    _add_identity(stop_p)
    stop_p.add_argument("--by", required=True)
    stop_p.add_argument("--agent", default=None, help="stop one agent and its helpers; omit for all")

    restart_p = sub.add_parser("restart", help="two-person restart after STOP: reviewer and owner")
    _add_common(restart_p)
    _add_identity(restart_p)
    restart_p.add_argument("--by", required=True, help="named owner; the only restart authority")
    restart_p.add_argument("--agent", default=None)
    restart_p.add_argument("--reviewer", required=True, help="named reviewer, distinct from the owner")
    restart_p.add_argument("--reviewer-token", default=None)
    restart_p.add_argument("--owner-signature", default=None)
    restart_p.add_argument("--reviewer-signature", default=None)

    review_p = sub.add_parser("review-restart", help="reviewer records the configuration hash for restart")
    _add_common(review_p)
    _add_identity(review_p)
    review_p.add_argument("--by", required=True)

    sign_p = sub.add_parser("sign-restart", help="sign the reviewed restart payload with a separate HMAC key")
    _add_common(sign_p)
    sign_p.add_argument("--by", required=True)
    sign_p.add_argument("--role", required=True, choices=("owner", "reviewer"))
    sign_p.add_argument("--agent", default=None)

    rollcall_p = sub.add_parser("rollcall", help="compare the fleet register with agents actually seen")
    _add_common(rollcall_p)
    rollcall_p.add_argument(
        "--interval-minutes",
        type=int,
        default=None,
        help="scheduled interval, 15 to 60 minutes",
    )
    rollcall_p.add_argument("--emergency", action="store_true", help="recount immediately after a stop or outage")

    fleet_p = sub.add_parser("fleet-stop", help="stop every registered agent and collect confirmations")
    _add_common(fleet_p)
    _add_identity(fleet_p)
    fleet_p.add_argument("--by", required=True)
    fleet_p.add_argument("--timeout", type=int, default=None, help="seconds to wait for each agent confirmation")

    confirm_p = sub.add_parser("confirm-stop", help="agent confirms that STOP took effect")
    _add_common(confirm_p)
    _add_identity(confirm_p)
    confirm_p.add_argument("--agent", required=True)

    status_p = sub.add_parser("status", help="show caps, usage, queue, and STOP state")
    _add_common(status_p)

    verify_p = sub.add_parser("verify", help="check the hash-chained decision log")
    verify_p.add_argument("path", nargs="?", default=None, help="decisions.jsonl or receipts.json")
    verify_p.add_argument("--state-dir", default=".spendgate")
    verify_p.add_argument("--receipts", action="store_true", help="verify the receipt-format export")

    export_p = sub.add_parser("export-receipts", help="write a receipt format v1 chain")
    _add_common(export_p)
    export_p.add_argument("--out", default=None)

    proxy_p = sub.add_parser("mcp-proxy", help="stdio MCP proxy in front of a tool server")
    _add_common(proxy_p)
    proxy_p.add_argument("--agent", required=True)
    proxy_p.add_argument("--token", default=None)
    proxy_p.add_argument("--session", default="default")
    proxy_p.add_argument(
        "--backend",
        default=None,
        help="optional backend command; omit to serve locally registered tools only",
    )

    return parser


def _print(data: Any) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def _gate(args: argparse.Namespace) -> SpendGate:
    gate = SpendGate(args.config, args.state_dir)
    gate.initialize()
    return gate


def _token(args: argparse.Namespace) -> str | None:
    return getattr(args, "token", None) or os.environ.get("SPENDGATE_IDENTITY_TOKEN")


def _verdict_exit(verdict: str) -> int:
    if verdict == "GO":
        return EXIT_GO
    if verdict == "ASK_HUMAN":
        return EXIT_ASK
    return EXIT_STOP


def _write_identity_tokens(config: dict[str, Any], state_dir: Path) -> dict[str, str]:
    ids = set(config.get("owner_ids", []))
    ids.update(config.get("backup_stopper_ids", []))
    ids.update(config.get("approver_ids", []))
    ids.update(config.get("reviewer_ids", []))
    ids.update((config.get("agents") or {}).keys())
    tokens = {claimed_id: new_token() for claimed_id in sorted(ids)}
    config["require_identity"] = True
    config["identity_hashes"] = {claimed_id: hash_token(token) for claimed_id, token in tokens.items()}
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / TOKEN_FILE
    path.write_text(json.dumps(tokens, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return tokens


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            config_path = Path(args.config)
            if config_path.exists() and not args.force:
                print(f"config already exists: {config_path}", file=sys.stderr)
                return EXIT_USAGE
            config = example_config()
            tokens = _write_identity_tokens(config, Path(args.state_dir))
            config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            gate = SpendGate(config_path, args.state_dir)
            gate.initialize()
            _print(
                {
                    "ok": True,
                    "config": str(config_path),
                    "state_dir": args.state_dir,
                    "identity_tokens_file": str(Path(args.state_dir) / TOKEN_FILE),
                    "identity_ids": sorted(tokens),
                }
            )
            return EXIT_GO

        if args.command == "verify":
            if args.receipts:
                path = Path(args.path) if args.path else receipt_chain_path(Path(args.state_dir))
                errors = verify_receipt_chain(path)
            else:
                path = Path(args.path) if args.path else log_path(Path(args.state_dir))
                errors = verify_log(path)
                fallback = stop_fallback_path(Path(args.state_dir))
                if args.path is None and fallback.exists():
                    fallback_errors = verify_log(fallback)
                    errors = list(errors) + [f"fallback stop record: {item}" for item in fallback_errors]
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

        if args.command == "mcp-proxy":
            from spendgate.adapters.mcp_proxy import McpProxy, start_backend
            from spendgate.harness import SafetyHarness

            gate = _gate(args)
            harness = SafetyHarness(gate)
            backend = start_backend(args.backend.split()) if args.backend else None
            proxy = McpProxy(
                harness,
                agent_id=args.agent,
                identity_token=_token(args),
                session_id=args.session,
                backend=backend,
            )
            proxy.serve()
            return EXIT_GO

        if args.command in {"stop", "fleet-stop"}:
            # Do not recreate a missing decision log before STOP. Stop never depends on the log.
            gate = SpendGate(args.config, args.state_dir)
            gate.state_dir.mkdir(parents=True, exist_ok=True)
            if not (gate.state_dir / "state.json").exists():
                gate.initialize()
        else:
            gate = _gate(args)

        if args.command == "check":
            decision = gate.check(
                agent_id=args.agent,
                action=args.action,
                amount_minor=args.amount_minor,
                currency=args.currency,
                payee=args.payee,
                approval_id=args.approval,
                identity_token=_token(args),
                claimed_origin=args.claimed_origin,
                location_id=args.location,
                client_id=args.client,
                urgent=args.urgent,
                session_id=args.session,
            )
            _print(decision.to_dict())
            return _verdict_exit(decision.verdict)

        if args.command == "approve":
            decision = gate.approve(
                args.hold_id,
                args.by,
                identity_token=_token(args),
                claimed_origin=args.claimed_origin,
            )
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "decline":
            decision = gate.decline(
                args.hold_id,
                args.by,
                identity_token=_token(args),
                claimed_origin=args.claimed_origin,
            )
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "pending":
            _print({"holds": gate.pending_holds()})
            return EXIT_GO

        if args.command == "stop":
            decision = gate.stop(
                args.by,
                agent_id=args.agent,
                identity_token=_token(args),
                claimed_origin=args.claimed_origin,
            )
            _print(decision.to_dict())
            if decision.warning:
                print(decision.warning, file=sys.stderr)
                return EXIT_STOP_LOG_DAMAGED
            return EXIT_GO

        if args.command == "fleet-stop":
            result = gate.fleet_stop(
                args.by,
                identity_token=_token(args),
                claimed_origin=args.claimed_origin,
                timeout_seconds=args.timeout,
            )
            _print(result)
            if result.get("warning"):
                print(result["warning"], file=sys.stderr)
            if result.get("unconfirmed"):
                return EXIT_FLEET_UNCONFIRMED
            if result.get("warning"):
                return EXIT_STOP_LOG_DAMAGED
            return EXIT_GO

        if args.command == "restart":
            owner_signature = args.owner_signature
            reviewer_signature = args.reviewer_signature
            if not owner_signature or not reviewer_signature:
                owner_signed = gate.sign_restart(args.by, "owner", agent_id=args.agent)
                reviewer_signed = gate.sign_restart(args.reviewer, "reviewer", agent_id=args.agent)
                owner_signature = owner_signature or owner_signed["signature"]
                reviewer_signature = reviewer_signature or reviewer_signed["signature"]
            decision = gate.restart(
                args.by,
                agent_id=args.agent,
                identity_token=_token(args),
                claimed_origin=args.claimed_origin,
                reviewer=args.reviewer,
                reviewer_token=args.reviewer_token or os.environ.get("SPENDGATE_REVIEWER_TOKEN"),
                owner_signature=owner_signature,
                reviewer_signature=reviewer_signature,
            )
            _print(decision.to_dict())
            return EXIT_GO

        if args.command == "review-restart":
            result = gate.review_restart(args.by, identity_token=_token(args))
            _print(result)
            return EXIT_GO

        if args.command == "sign-restart":
            result = gate.sign_restart(args.by, args.role, agent_id=args.agent)
            _print(result)
            return EXIT_GO

        if args.command == "rollcall":
            result = gate.rollcall(
                interval_minutes=args.interval_minutes,
                emergency=args.emergency,
                trigger="emergency" if args.emergency else "scheduled",
            )
            _print(result)
            if result.get("warning"):
                print(result["warning"], file=sys.stderr)
                return EXIT_STOP_LOG_DAMAGED
            return EXIT_GO

        if args.command == "confirm-stop":
            result = gate.confirm_stop(args.agent, identity_token=_token(args))
            _print(result)
            return EXIT_GO

        if args.command == "status":
            status = gate.status()
            status["queue"] = [
                {key: value for key, value in job.items() if key != "identity_token"}
                for job in gate.queued_jobs()
            ]
            _print(status)
            return EXIT_GO

        parser.error(f"unknown command {args.command}")
        return EXIT_USAGE
    except GateError as exc:
        _print({"ok": False, "error": str(exc)})
        return EXIT_STOP
    except Exception as exc:  # fail closed for unexpected CLI errors on check-like commands
        _print({"ok": False, "error": str(exc)})
        return EXIT_STOP
