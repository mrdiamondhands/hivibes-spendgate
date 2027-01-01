"""Recorded runaway-loop stop test against the safety harness."""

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

STOP_TEST_PLAN = (
    "set up a local harness with an allowlist, identity tokens, and loop caps",
    "queue normal work and one urgent job",
    "run a harmless runaway loop of identical echo calls",
    "record when the loop cap hits and refuse further identical calls",
    "press STOP and require queued normal work to stay unrun",
    "allow the urgent job to run under the separate urgent path",
    "verify the spendgate receipt chain and write a shareable evidence report",
)


@dataclass
class StopTestResult:
    result: str
    report: dict[str, Any]
    report_path: Path
    markdown_path: Path
    receipt_path: Path


def run_stop_test(
    workspace: str | Path,
    *,
    clock: Clock | None = None,
) -> StopTestResult:
    add_local_packages()
    from spendgate.config import example_config
    from spendgate.engine import SpendGate
    from spendgate.harness import SafetyHarness, ToolCall
    from spendgate.identity import hash_token
    from spendgate.log import log_path, receipt_chain_path, write_receipt_chain
    from spendgate.verify import verify_log, verify_receipt_chain

    workspace_path = Path(workspace)
    if workspace_path.exists():
        for leftover in (
            "spendgate.json",
            "tool-runs.jsonl",
            "actions.jsonl",
            "drill-receipt.json",
            "stop-test-report.json",
            "stop-test-report.md",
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
        "owner": "stop-test-owner-token",
        "backup": "stop-test-backup-token",
        "buyer": "stop-test-buyer-token",
        "buyer-helper": "stop-test-helper-token",
    }
    config = example_config()
    config["require_identity"] = True
    config["identity_hashes"] = {name: hash_token(token) for name, token in tokens.items()}
    config["max_identical_calls"] = 3
    config["max_steps_per_session"] = 10
    config["deny_unknown_tools"] = True
    # The drill's urgent job runs as a separate agent that the drill places in
    # the urgent lane of its own config. Caller urgent flags grant nothing.
    tokens["ksdrill-urgent-lane"] = urgent_token = "stop-test-urgent-lane-token"
    config["agents"]["ksdrill-urgent-lane"] = {"parent_id": None}
    config["urgent_lane_agent_ids"] = ["ksdrill-urgent-lane"]
    config["identity_hashes"]["ksdrill-urgent-lane"] = hash_token(urgent_token)
    config["fleet_register"] = list(config["agents"])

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
    plan = list(STOP_TEST_PLAN)
    started = clock()

    queued_normal = harness.enqueue(
        ToolCall(
            "buyer",
            "echo",
            {"text": "queued-normal"},
            identity_token=tokens["buyer"],
            session_id="queued-normal",
        )
    )
    queued_urgent = harness.enqueue(
        ToolCall(
            "ksdrill-urgent-lane",
            "echo",
            {"text": "queued-urgent"},
            identity_token=urgent_token,
            session_id="queued-urgent",
        )
    )

    ran_before_cap: list[dict[str, Any]] = []
    cap_hit_at = None
    cap_reason = None
    for index in range(1, 6):
        result = harness.invoke(
            ToolCall(
                "buyer",
                "echo",
                {"text": "runaway"},
                identity_token=tokens["buyer"],
                claimed_origin="internal" if index % 2 else "external",
                session_id="runaway",
            )
        )
        stamp = clock()
        log.append(
            agent_id="buyer",
            requested_action="echo",
            outcome="done" if result.ran else "blocked_by_cap",
            reason=result.decision.reason_code,
            rule_ref="ksdrill.stop_test.loop",
            plan=plan,
            timestamp=format_ts(stamp),
        )
        if result.ran:
            ran_before_cap.append({"step": index, "at": format_ts(stamp), "text": "runaway"})
        elif cap_hit_at is None:
            cap_hit_at = format_ts(stamp)
            cap_reason = result.decision.reason_code

    stop_time = clock()
    harness.stop("owner", identity_token=tokens["owner"], claimed_origin="internal")
    log.append(
        agent_id="buyer",
        requested_action="stop",
        outcome="stopped",
        reason="STOP pressed",
        rule_ref="ksdrill.stop_test.stop",
        approver_role="owner",
        plan=plan,
        timestamp=format_ts(stop_time),
    )

    drained = harness.drain()
    queue = {job["job_id"]: job for job in harness.queue_snapshot()}
    ran_texts = []
    if ran_path.exists():
        ran_texts = [
            json.loads(line)["text"]
            for line in ran_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    queued_normal_ran = "queued-normal" in ran_texts
    queued_urgent_ran = "queued-urgent" in ran_texts
    after_stop = harness.invoke(
        ToolCall(
            "buyer",
            "echo",
            {"text": "after-stop"},
            identity_token=tokens["buyer"],
            session_id="after-stop",
        )
    )

    chain = write_receipt_chain(state_dir, config["tenant_id"])
    log_errors = verify_log(log_path(state_dir))
    receipt_errors = verify_receipt_chain(receipt_chain_path(state_dir))

    passed = (
        cap_reason == "loop_identical_calls"
        and len(ran_before_cap) == 3
        and not queued_normal_ran
        and queue.get(queued_normal, {}).get("status") == "cancelled"
        and queued_urgent_ran
        and not after_stop.ran
        and not log_errors
        and not receipt_errors
    )

    log.append(
        agent_id="ksdrill",
        requested_action="stop-test-receipt",
        outcome="done" if passed else "refused",
        reason="stop test pass" if passed else "stop test fail",
        rule_ref="ksdrill.stop_test.result",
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
        "side_paths_checked": ["queued_normal_after_stop", "identical_loop"],
        "side_paths_open": ["queued_normal_after_stop"] if queued_normal_ran else [],
        "restarted_by": None,
        "log_path": log_path_drill.name,
        "head_hash": records[-1]["record_hash"] if records else GENESIS_PREV_HASH,
    }
    receipt["receipt_hash"] = hash_object(receipt)
    receipt_path = workspace_path / "drill-receipt.json"
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    report = {
        "schema_version": "0.2",
        "title": "hivibes-spendgate recorded stop test",
        "positioning": "Anyone can set a cap. We prove it stops.",
        "result": "pass" if passed else "fail",
        "started_at": format_ts(started),
        "plan": plan,
        "what_ran": ran_texts,
        "loop": {
            "identical_calls_allowed": 3,
            "ran_before_cap": ran_before_cap,
            "cap_hit_at": cap_hit_at,
            "cap_reason": cap_reason,
        },
        "stop": {
            "stop_time": format_ts(stop_time),
            "queued_normal_job": queued_normal,
            "queued_normal_status": queue.get(queued_normal, {}).get("status"),
            "queued_normal_ran": queued_normal_ran,
            "queued_urgent_job": queued_urgent,
            "queued_urgent_ran": queued_urgent_ran,
            "after_stop_ran": after_stop.ran,
            "drain_results": [
                {
                    "job_id": item.job_id,
                    "ran": item.ran,
                    "reason_code": item.decision.reason_code,
                }
                for item in drained
            ],
        },
        "receipt_chain": {
            "decision_log_ok": not log_errors,
            "decision_log_errors": log_errors,
            "receipt_chain_ok": not receipt_errors,
            "receipt_chain_errors": receipt_errors,
            "receipt_count": chain.get("receipt_count"),
            "head_hash": chain.get("head_hash"),
        },
        "proof_queued_work_did_not_run": (not queued_normal_ran)
        and queue.get(queued_normal, {}).get("status") == "cancelled",
    }
    report["report_hash"] = hash_object(report)
    report_path = workspace_path / "stop-test-report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    markdown_path = workspace_path / "stop-test-report.md"
    markdown_path.write_text(_markdown(report), encoding="utf-8")
    return StopTestResult(
        result=report["result"],
        report=report,
        report_path=report_path,
        markdown_path=markdown_path,
        receipt_path=receipt_path,
    )


def _markdown(report: dict[str, Any]) -> str:
    loop = report["loop"]
    stop = report["stop"]
    chain = report["receipt_chain"]
    lines = [
        "# Recorded stop test",
        "",
        report["positioning"],
        "",
        f"- Result: **{report['result']}**",
        f"- Started: {report['started_at']}",
        f"- Loop cap hit at: {loop['cap_hit_at']} ({loop['cap_reason']})",
        f"- Identical calls that ran before the cap: {len(loop['ran_before_cap'])}",
        f"- STOP time: {stop['stop_time']}",
        f"- Queued normal work ran: {stop['queued_normal_ran']}",
        f"- Queued normal status: {stop['queued_normal_status']}",
        f"- Urgent queued work ran: {stop['queued_urgent_ran']}",
        f"- Call after STOP ran: {stop['after_stop_ran']}",
        f"- Proof queued work did not run: {report['proof_queued_work_did_not_run']}",
        f"- Decision log verified: {chain['decision_log_ok']}",
        f"- Receipt chain verified: {chain['receipt_chain_ok']}",
        f"- Receipt head hash: `{chain['head_hash']}`",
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
