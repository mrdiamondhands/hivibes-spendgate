from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from spendgate.cli import EXIT_GO, EXIT_STOP, EXIT_STOP_LOG_DAMAGED, main
from spendgate.engine import GateError
from spendgate.log import log_path, read_records, stop_fallback_path
from spendgate.verify import verify_log
from tests.helpers import make_gate, two_person_restart, write_config


class StopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stop_blocks_later_checks(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.decision, "stopped")

    def test_stop_blocks_helper(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner", agent_id="buyer")
        decision = gate.check("buyer-helper", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.decision, "stopped")

    def test_backup_can_stop(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.stop("backup")
        self.assertEqual(decision.decision, "stopped")
        blocked = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(blocked.decision, "stopped")

    def test_backup_cannot_restart(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("backup")
        with self.assertRaises(GateError) as caught:
            gate.restart("backup")
        self.assertIn("cannot restart", str(caught.exception))
        blocked = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(blocked.decision, "stopped")

    def test_owner_restart_is_logged_and_allows_spend(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        restarted = two_person_restart(gate)
        self.assertEqual(restarted.decision, "restarted")
        records = read_records(log_path(self.root / "state"))
        self.assertEqual(records[-1]["decision"], "restarted")
        self.assertEqual(records[-1]["actor_id"], "owner")
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")

    def test_corrupt_state_fails_closed(self) -> None:
        gate, _ = make_gate(self.root)
        (self.root / "state" / "state.json").write_text("{not-json", encoding="utf-8")
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "fail_closed")

    def test_missing_state_fails_closed(self) -> None:
        gate, _ = make_gate(self.root)
        (self.root / "state" / "state.json").unlink()
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertNotEqual(decision.verdict, "GO")

    def test_missing_config_fails_closed(self) -> None:
        gate, _ = make_gate(self.root)
        (self.root / "spendgate.json").unlink()
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "fail_closed")

    def test_tampered_log_fails_closed(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        path = log_path(self.root / "state")
        lines = path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["amount_minor"] = 1
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "fail_closed")

    def test_unknown_person_cannot_stop(self) -> None:
        gate, _ = make_gate(self.root)
        with self.assertRaises(GateError):
            gate.stop("stranger")

    def _assert_stopped_despite_log_damage(self, gate) -> None:
        decision = gate.stop("owner")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.decision, "stopped")
        self.assertEqual(decision.reason_code, "stop_engaged")
        self.assertIsNotNone(decision.warning)
        self.assertIn("fallback stop record", decision.warning or "")
        blocked = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")
        self.assertNotEqual(blocked.verdict, "GO")
        fallback = stop_fallback_path(self.root / "state")
        self.assertTrue(fallback.exists())
        self.assertEqual(verify_log(fallback), [])
        records = read_records(fallback)
        stopped = [record for record in records if record["decision"] == "stopped"]
        self.assertTrue(stopped)
        self.assertEqual(stopped[-1]["actor_id"], "owner")
        self.assertEqual(stopped[-1]["channel"], "stop_fallback")
        self.assertTrue(any(record["decision"] == "rollcall" for record in records))
        with self.assertRaises(Exception) as caught:
            two_person_restart(gate)
        self.assertIn("log", str(caught.exception).lower())
        still_blocked = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(still_blocked.verdict, "STOP")

    def test_stop_with_corrupted_log(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        path = log_path(self.root / "state")
        lines = path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["amount_minor"] = 1
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        self._assert_stopped_despite_log_damage(gate)
        state = json.loads((self.root / "state" / "state.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(state.get("global_stop"))

    def test_stop_with_missing_log(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        log_path(self.root / "state").unlink()
        self._assert_stopped_despite_log_damage(gate)
        self.assertFalse(log_path(self.root / "state").exists())

    def test_stop_with_read_only_log(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        path = log_path(self.root / "state")
        os.chmod(path, stat.S_IREAD)
        try:
            decision = gate.stop("owner")
            self.assertEqual(decision.verdict, "STOP")
            self.assertIsNotNone(decision.warning)
            blocked = gate.check("buyer", "pay", 100, "USD", "office-supplies")
            self.assertEqual(blocked.verdict, "STOP")
            fallback = stop_fallback_path(self.root / "state")
            self.assertTrue(fallback.exists())
            self.assertEqual(verify_log(fallback), [])
            state = json.loads((self.root / "state" / "state.json").read_text(encoding="utf-8"))
            self.assertIsNotNone(state.get("global_stop"))
            restarted_blocked = gate.check("buyer", "pay", 10, "USD", "office-supplies")
            self.assertEqual(restarted_blocked.verdict, "STOP")
            with self.assertRaises(Exception) as caught:
                two_person_restart(gate)
            self.assertIn("review", str(caught.exception).lower())
        finally:
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)

    def test_stop_with_truncated_chain(self) -> None:
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        gate.check("buyer", "pay", 50, "USD", "office-supplies")
        path = log_path(self.root / "state")
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 2)
        path.write_text(lines[0] + "\n" + lines[1][:24], encoding="utf-8")
        self.assertTrue(verify_log(path))
        self._assert_stopped_despite_log_damage(gate)

    def test_healthy_stop_still_writes_the_decision_log(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.stop("owner")
        self.assertIsNone(decision.warning)
        records = read_records(log_path(self.root / "state"))
        decisions = [record["decision"] for record in records]
        self.assertIn("stopped", decisions)
        self.assertIn("rollcall", decisions)
        self.assertFalse(stop_fallback_path(self.root / "state").exists())

    def test_restart_blocked_when_log_is_damaged(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner")
        path = log_path(self.root / "state")
        path.write_text(path.read_text(encoding="utf-8") + "{not-json\n", encoding="utf-8")
        with self.assertRaises(Exception):
            two_person_restart(gate)
        blocked = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(blocked.verdict, "STOP")

    def test_cli_stop_with_damaged_log_halts_and_returns_distinct_status(self) -> None:
        config = self.root / "spendgate.json"
        state = self.root / "state"
        write_config(config)
        common = ["--config", str(config), "--state-dir", str(state)]
        self.assertEqual(
            main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "100", "--currency", "USD", "--payee", "office-supplies"]),
            EXIT_GO,
        )
        path = log_path(state)
        path.write_text(path.read_text(encoding="utf-8") + "{broken\n", encoding="utf-8")
        self.assertEqual(main(["stop", *common, "--by", "owner"]), EXIT_STOP_LOG_DAMAGED)
        payload = json.loads((state / "state.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(payload.get("global_stop"))
        self.assertEqual(
            main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "10", "--currency", "USD", "--payee", "office-supplies"]),
            EXIT_STOP,
        )
        self.assertTrue(stop_fallback_path(state).exists())
        self.assertEqual(
            main(["restart", *common, "--by", "owner", "--reviewer", "reviewer"]),
            EXIT_STOP,
        )


if __name__ == "__main__":
    unittest.main()
