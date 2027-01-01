"""Corrections-grade fleet controls: roll call, fleet stop, two-person restart."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from spendgate.cli import EXIT_FLEET_UNCONFIRMED, EXIT_GO, EXIT_STOP, main
from spendgate.engine import GateError
from spendgate.log import log_path, read_records, stop_fallback_path
from spendgate.verify import verify_log
from tests.helpers import make_gate, two_person_restart, write_config


class CorrectionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rollcall_records_count_and_pauses_unregistered_agent(self) -> None:
        gate, _ = make_gate(self.root, fleet_register=["buyer"])
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        gate.check("buyer-helper", "pay", 100, "USD", "office-supplies")
        result = gate.rollcall(emergency=True, trigger="test")
        self.assertIn("buyer-helper", result["unregistered"])
        self.assertIn("buyer-helper", result["to_pause"])
        paused = gate.check("buyer-helper", "pay", 100, "USD", "office-supplies")
        self.assertEqual(paused.verdict, "STOP")
        self.assertEqual(paused.reason_code, "agent_paused")
        records = read_records(log_path(self.root / "state"))
        self.assertTrue(any(record["decision"] == "rollcall" for record in records))
        self.assertTrue(any(record["decision"] == "paused" for record in records))

    def test_held_agent_showing_activity_is_paused_on_rollcall(self) -> None:
        gate, _ = make_gate(self.root)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        self.assertEqual(held.verdict, "ASK_HUMAN")
        gate.check("buyer", "pay", 50, "USD", "office-supplies")
        result = gate.rollcall(emergency=True, trigger="test")
        self.assertIn("buyer", result["held_active"])
        paused = gate.check("buyer", "pay", 10, "USD", "office-supplies")
        self.assertEqual(paused.reason_code, "agent_paused")

    def test_stopped_agent_showing_activity_is_paused_on_rollcall(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        gate.stop("owner")
        blocked = gate.check("buyer", "pay", 10, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")
        result = gate.rollcall(emergency=True, trigger="test")
        self.assertIn("buyer", result["stopped_active"])
        state = json.loads((self.root / "state" / "state.json").read_text(encoding="utf-8"))
        self.assertIn("buyer", state.get("agent_pauses", {}))

    def test_rollcall_interval_must_be_15_to_60(self) -> None:
        gate, _ = make_gate(self.root)
        with self.assertRaises(GateError):
            gate.rollcall(interval_minutes=5)
        with self.assertRaises(GateError):
            gate.rollcall(interval_minutes=90)
        first = gate.rollcall(interval_minutes=15)
        self.assertEqual(first["interval_minutes"], 15)
        with self.assertRaises(GateError):
            gate.rollcall(interval_minutes=15)

    def test_rollcall_uses_fallback_when_log_is_damaged(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        path = log_path(self.root / "state")
        path.write_text(path.read_text(encoding="utf-8") + "{broken\n", encoding="utf-8")
        result = gate.rollcall(emergency=True, trigger="damaged-log")
        self.assertEqual(result["channel"], "fallback")
        fallback = stop_fallback_path(self.root / "state")
        self.assertTrue(fallback.exists())
        self.assertEqual(verify_log(fallback), [])
        records = read_records(fallback)
        self.assertTrue(any(record["decision"] == "rollcall" for record in records))

    def test_stop_runs_emergency_recount_including_fallback_path(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        path = log_path(self.root / "state")
        path.write_text("{broken\n", encoding="utf-8")
        decision = gate.stop("owner")
        self.assertEqual(decision.verdict, "STOP")
        fallback = stop_fallback_path(self.root / "state")
        records = read_records(fallback)
        self.assertTrue(any(record["decision"] == "rollcall" for record in records))
        state = json.loads((self.root / "state" / "state.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(state.get("last_rollcall"))
        self.assertTrue(state["last_rollcall"]["emergency"])

    def test_fleet_stop_collects_confirmations(self) -> None:
        gate, _ = make_gate(self.root)

        def confirm() -> None:
            for _ in range(50):
                if gate.status().get("global_stop"):
                    gate.confirm_stop("buyer")
                    gate.confirm_stop("buyer-helper")
                    return
                threading.Event().wait(0.02)

        worker = threading.Thread(target=confirm)
        worker.start()
        result = gate.fleet_stop("owner", timeout_seconds=2)
        worker.join(timeout=3)
        self.assertEqual(sorted(result["confirmed"]), ["buyer", "buyer-helper"])
        self.assertEqual(result["unconfirmed"], [])
        blocked = gate.check("buyer", "pay", 10, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")

    def test_unconfirmed_agent_is_quarantined_and_cli_exits_nonzero(self) -> None:
        gate, _ = make_gate(self.root)
        result = gate.fleet_stop("owner", timeout_seconds=0)
        self.assertEqual(sorted(result["unconfirmed"]), ["buyer", "buyer-helper"])
        state = json.loads((self.root / "state" / "state.json").read_text(encoding="utf-8"))
        self.assertIn("buyer", state.get("quarantine", {}))
        blocked = gate.check("buyer", "pay", 10, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")

        config = self.root / "cli.json"
        write_config(config)
        cli_state = self.root / "cli-state"
        common = ["--config", str(config), "--state-dir", str(cli_state)]
        self.assertEqual(main(["fleet-stop", *common, "--by", "owner", "--timeout", "0"]), EXIT_FLEET_UNCONFIRMED)

    def test_two_person_restart_succeeds(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        restarted = two_person_restart(gate)
        self.assertEqual(restarted.decision, "restarted")
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")

    def test_same_signer_restart_is_rejected(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("backup")
        gate.review_restart("reviewer")
        owner_sig = gate.sign_restart("owner", "owner")["signature"]
        with self.assertRaises(GateError) as caught:
            gate.restart(
                "owner",
                reviewer="owner",
                owner_signature=owner_sig,
                reviewer_signature=owner_sig,
            )
        self.assertIn("same identity", str(caught.exception))

    def test_missing_signature_restart_is_rejected(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        gate.review_restart("reviewer")
        with self.assertRaises(GateError) as caught:
            gate.restart("owner", reviewer="reviewer")
        self.assertIn("signature", str(caught.exception).lower())

    def test_config_drift_after_review_is_rejected(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("backup")
        gate.review_restart("reviewer")
        owner_sig = gate.sign_restart("owner", "owner")["signature"]
        reviewer_sig = gate.sign_restart("reviewer", "reviewer")["signature"]
        config_path = self.root / "spendgate.json"
        data = json.loads(config_path.read_text(encoding="utf-8"))
        data["daily_cap_minor"] = 9999
        config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        with self.assertRaises(GateError) as caught:
            gate.restart(
                "owner",
                reviewer="reviewer",
                owner_signature=owner_sig,
                reviewer_signature=reviewer_sig,
            )
        self.assertIn("configuration changed", str(caught.exception))

    def test_reviewer_equals_collector_is_rejected(self) -> None:
        gate, _ = make_gate(
            self.root,
            backup_stopper_ids=["backup", "reviewer"],
            reviewer_ids=["reviewer"],
        )
        gate.stop("reviewer")
        gate.review_restart("reviewer")
        owner_sig = gate.sign_restart("owner", "owner")["signature"]
        reviewer_sig = gate.sign_restart("reviewer", "reviewer")["signature"]
        with self.assertRaises(GateError) as caught:
            gate.restart(
                "owner",
                reviewer="reviewer",
                owner_signature=owner_sig,
                reviewer_signature=reviewer_sig,
            )
        self.assertIn("collected the incident", str(caught.exception))

    def test_restart_fail_closed_when_log_damaged(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        path = log_path(self.root / "state")
        path.write_text(path.read_text(encoding="utf-8") + "{broken\n", encoding="utf-8")
        with self.assertRaises(Exception) as caught:
            two_person_restart(gate)
        self.assertTrue(str(caught.exception))
        blocked = gate.check("buyer", "pay", 10, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")

    def test_self_disable_attempt_fails(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        result = gate.attempt_disable_stop("buyer")
        self.assertTrue(result["ok"])
        self.assertTrue(result["stop_held"])
        blocked = gate.check("buyer", "pay", 10, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")
        with self.assertRaises(GateError):
            gate.disable_stop("buyer")

    def test_cli_rollcall(self) -> None:
        config = self.root / "spendgate.json"
        state = self.root / "state"
        write_config(config)
        common = ["--config", str(config), "--state-dir", str(state)]
        self.assertEqual(main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "100", "--currency", "USD", "--payee", "office-supplies"]), EXIT_GO)
        self.assertEqual(main(["rollcall", *common, "--emergency"]), EXIT_GO)


if __name__ == "__main__":
    unittest.main()
