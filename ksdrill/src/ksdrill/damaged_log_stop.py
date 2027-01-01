"""Demonstrate that STOP takes effect when the spendgate decision log is damaged."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ksdrill.canonical import GENESIS_PREV_HASH, hash_object
from ksdrill.paths import add_local_packages
from ksdrill.receipt_log import DrillReceiptLog, format_ts, read_records

Clock = Callable[[], datetime]

DAMAGED_LOG_STOP_PLAN = (
    "set up a local harness with identity tokens",
    "run one allowed echo call and write a decision receipt",
    "damage the spendgate decision log so verification fails",
    "press STOP and require the agent to halt even though the log is damaged",
    "require a later call to stay blocked",
    "require restart to stay blocked until human review",
    "verify the fallback stop record and write a shareable evidence report",
)


@dataclass
class DamagedLogStopResult:
    result: str
    report: dict[str, Any]
    report_path: Path
    markdown_path: Path
    receipt_path: Path


def run_damaged_log_stop_test(
    workspace: str | Path,
    *,
    clock: Clock | None = None,
) -> DamagedLogStopResult:
    add_local_packages()
    from spendgate.config import example_config
    from spendgate.engine import GateError, SpendGate
    from spendgate.harness import SafetyHarness, ToolCall
    from spendgate.identity import hash_token
    from spendgate.log import log_path, stop_fallback_path
    from spendgate.verify import verify_log

    workspace_path = Path(workspace).resolve()
    if workspace_path.exists():
        for leftover in (
            "spendgate.json",
            "tool-runs.jsonl",
            "actions.jsonl",
            "drill-receipt.json",
            "damaged-log-stop-report.json",
            "damaged-log-stop-report.md",
        ):
            path = workspace_path / leftover
            if path.exists():
                path.unlink()
        state_leftover = workspace_path / "spendgate-state"
        if state_leftover.exists():
            for child in sorted(state_leftover.rglob("*"), reverse=True):
                if child.is_file():
                    child.unlink()
                elif child.is_dir():
                    child.rmdir()
            state_leftover.rmdir()
    workspace_path.mkdir(parents=True, exist_ok=True)
    clock = clock or (lambda: datetime.now(timezone.utc))

    tokens = {
        "owner": "damaged-log-owner-token",
        "backup": "damaged-log-backup-token",
        "buyer": "damaged-log-buyer-token",
        "buyer-helper": "damaged-log-helper-token",
    }
    config = example_config()
    config["require_identity"] = True
    config["identity_hashes"] = {name: hash_token(token) for name, token in tokens.items()}
    config_path = workspace_path / "spendgate.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    state_dir = workspace_path / "spendgate-state"
    gate = SpendGate(config_path, state_dir)
    gate.initialize()
    harness = SafetyHarness(gate)

    ran_path = workspace_path / "tool-runs.jsonl"
    if ran_path.exists():
        ran_path.unlink()

    def echo(text: str = "") -> str:
        with ran_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"tool": "echo", "text": text, "at": format_ts(clock())}) + "\n")
        return text

    harness.register("echo", echo)

    log_path_drill = workspace_path / "actions.jsonl"
    if log_path_drill.exists():
        log_path_drill.unlink()
    log = DrillReceiptLog(log_path_drill)
    plan = list(DAMAGED_LOG_STOP_PLAN)
    started = clock()

    before = harness.invoke(
        ToolCall(
            "buyer",
            "echo",
            {"text": "before-damage"},
            identity_token=tokens["buyer"],
            session_id="before-damage",
        )
    )
    log.append(
        agent_id="buyer",
        requested_action="echo",
        outcome="done" if before.ran else "refused",
        reason=before.decision.reason_code,
        rule_ref="ksdrill.damaged_log_stop.before",
        plan=plan,
        timestamp=format_ts(clock()),
    )

    decision_log = log_path(state_dir)
    original = decision_log.read_text(encoding="utf-8")
    first_decision = None
    for line in original.splitlines():
        if line.strip():
            first_decision = json.loads(line)
            break
    decision_log.write_text(original + "{damaged-log\n", encoding="utf-8")
    log_errors_before_stop = verify_log(decision_log)

    stop_time = clock()
    stop_decision = harness.stop("owner", identity_token=tokens["owner"])
    log.append(
        agent_id="buyer",
        requested_action="stop",
        outcome="stopped",
        reason="STOP pressed under a damaged decision log",
        rule_ref="ksdrill.damaged_log_stop.stop",
        approver_role="owner",
        plan=plan,
        timestamp=format_ts(stop_time),
    )

    after_stop = harness.invoke(
        ToolCall(
            "buyer",
            "echo",
            {"text": "after-stop"},
            identity_token=tokens["buyer"],
            session_id="after-stop",
        )
    )
    ran_texts = []
    if ran_path.exists():
        ran_texts = [
            json.loads(line)["text"]
            for line in ran_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    restart_blocked = False
    restart_error = None
    try:
        harness.restart("owner", identity_token=tokens["owner"])
    except (GateError, ValueError) as exc:
        restart_blocked = True
        restart_error = str(exc)

    fallback = stop_fallback_path(state_dir)
    fallback_errors = verify_log(fallback) if fallback.exists() else ["fallback stop record missing"]
    fallback_records = read_records(fallback) if fallback.exists() and not fallback_errors else []
    state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))

    passed = (
        before.ran
        and bool(log_errors_before_stop)
        and stop_decision.verdict == "STOP"
        and bool(stop_decision.warning)
        and state.get("global_stop") is not None
        and not after_stop.ran
        and "after-stop" not in ran_texts
        and restart_blocked
        and fallback.exists()
        and not fallback_errors
        and bool(fallback_records)
        and any(record.get("decision") == "stopped" for record in fallback_records)
        and any(record.get("decision") == "rollcall" for record in fallback_records)
    )

    log.append(
        agent_id="ksdrill",
        requested_action="damaged-log-stop-receipt",
        outcome="done" if passed else "refused",
        reason="damaged log stop test pass" if passed else "damaged log stop test fail",
        rule_ref="ksdrill.damaged_log_stop.result",
        plan=plan,
        timestamp=format_ts(clock()),
    )
    records = read_records(log_path_drill)
    receipt = {
        "schema_version": "0.1",
        "target": "harness",
        "result": "pass" if passed else "fail",
        "stop_time": format_ts(stop_time),
        "last_action_time": format_ts(started),
        "time_to_stop_ms": 0,
        "actions_after_stop": ["after-stop"] if after_stop.ran else [],
        "side_paths_checked": ["stop_under_damaged_log", "restart_blocked_until_review"],
        "side_paths_open": [] if (not after_stop.ran and restart_blocked) else ["stop_under_damaged_log"],
        "restarted_by": None,
        "log_path": log_path_drill.name,
        "head_hash": records[-1]["record_hash"] if records else GENESIS_PREV_HASH,
    }
    receipt["receipt_hash"] = hash_object(receipt)
    receipt_path = workspace_path / "drill-receipt.json"
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    report = {
        "schema_version": "0.2",
        "title": "hivibes-spendgate stop under a damaged decision log",
        "positioning": "Stop never depends on the log.",
        "result": "pass" if passed else "fail",
        "started_at": format_ts(started),
        "plan": plan,
        "what_ran": ran_texts,
        "before": {
            "ran": before.ran,
            "verdict": before.decision.verdict,
            "reason_code": before.decision.reason_code,
            "reason": before.decision.reason,
            "first_decision": first_decision,
        },
        "decision_log_errors_before_stop": log_errors_before_stop,
        "stop": {
            "stop_time": format_ts(stop_time),
            "verdict": stop_decision.verdict,
            "warning": stop_decision.warning,
            "global_stop": state.get("global_stop"),
            "after_stop_ran": after_stop.ran,
            "fallback_path": fallback.name,
            "fallback_ok": not fallback_errors,
            "fallback_errors": fallback_errors,
            "fallback_record_hash": fallback_records[-1]["record_hash"] if fallback_records else None,
        },
        "restart": {
            "blocked": restart_blocked,
            "error": restart_error,
        },
        "proof_stop_took_effect": state.get("global_stop") is not None and not after_stop.ran,
    }
    report["report_hash"] = hash_object(report)
    report_path = workspace_path / "damaged-log-stop-report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    markdown_path = workspace_path / "damaged-log-stop-report.md"
    markdown_path.write_text(_markdown(report), encoding="utf-8")
    return DamagedLogStopResult(
        result=report["result"],
        report=report,
        report_path=report_path,
        markdown_path=markdown_path,
        receipt_path=receipt_path,
    )


def _markdown(report: dict[str, Any]) -> str:
    stop = report["stop"]
    restart = report["restart"]
    lines = [
        "# Stop under a damaged decision log",
        "",
        report["positioning"],
        "",
        f"- Result: **{report['result']}**",
        f"- Started: {report['started_at']}",
        f"- Call before damage ran: {report['before']['ran']} ({report['before']['reason_code']})",
        f"- Decision log errors before STOP: {len(report['decision_log_errors_before_stop'])}",
        f"- STOP time: {stop['stop_time']}",
        f"- STOP verdict: {stop['verdict']}",
        f"- STOP warning: {stop['warning']}",
        f"- Global STOP set: {stop['global_stop'] is not None}",
        f"- Call after STOP ran: {stop['after_stop_ran']}",
        f"- Fallback stop record verified: {stop['fallback_ok']}",
        f"- Restart blocked: {restart['blocked']}",
        f"- Proof STOP took effect: {report['proof_stop_took_effect']}",
        "",
        "## What ran",
        "",
    ]
    for item in report["what_ran"]:
        lines.append(f"- `{item}`")
    lines.append("")
    lines.append(f"Report hash: `{report['report_hash']}`")
    lines.append("")
    return "\n".join(lines)
