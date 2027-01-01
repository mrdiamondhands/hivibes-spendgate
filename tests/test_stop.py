from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from spendgate.engine import GateError
from spendgate.log import log_path, read_records
from tests.helpers import make_gate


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
        restarted = gate.restart("owner")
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


if __name__ == "__main__":
    unittest.main()
