from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import allow_known, make_gate, write_config
from spendgate.engine import SpendGate


class HelperInheritanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_helper_spend_counts_against_parent_cap(self) -> None:
        gate, _ = make_gate(
            self.root,
            daily_cap_minor=1000,
            monthly_cap_minor=5000,
            approval_threshold_minor=2000,
        )
        allow_known(gate, 600, agent="buyer")
        decision = gate.check("buyer-helper", "pay", 400, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")
        self.assertEqual(decision.billing_agent_id, "buyer")
        blocked = gate.check("buyer", "pay", 1, "USD", "office-supplies")
        self.assertEqual(blocked.decision, "blocked_by_cap")

    def test_helper_cannot_exceed_parent_cap(self) -> None:
        gate, _ = make_gate(
            self.root,
            daily_cap_minor=1000,
            monthly_cap_minor=5000,
            approval_threshold_minor=2000,
        )
        allow_known(gate, 700, agent="buyer")
        decision = gate.check("buyer-helper", "pay", 301, "USD", "office-supplies")
        self.assertEqual(decision.decision, "blocked_by_cap")

    def test_helper_config_cap_is_ignored(self) -> None:
        config = write_config(
            self.root / "spendgate.json",
            daily_cap_minor=1000,
            monthly_cap_minor=5000,
            approval_threshold_minor=2000,
        )
        data = json.loads(config.read_text(encoding="utf-8"))
        data["agents"]["buyer-helper"]["daily_cap_minor"] = 999999
        data["agents"]["buyer-helper"]["monthly_cap_minor"] = 999999
        config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        gate = SpendGate(config, self.root / "state")
        gate.initialize()
        decision = gate.check("buyer-helper", "pay", 1001, "USD", "office-supplies")
        self.assertEqual(decision.decision, "blocked_by_cap")

    def test_helper_inherits_approval_rules(self) -> None:
        gate, _ = make_gate(self.root, approval_threshold_minor=2500)
        new_payee = gate.check("buyer-helper", "pay", 100, "USD", "new-vendor")
        self.assertEqual(new_payee.decision, "held_for_approval")
        high = gate.check("buyer-helper", "pay", 2501, "USD", "office-supplies")
        self.assertEqual(high.reason_code, "amount_above_threshold")

    def test_helper_inherits_parent_stop(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner", agent_id="buyer")
        decision = gate.check("buyer-helper", "pay", 50, "USD", "office-supplies")
        self.assertEqual(decision.decision, "stopped")
        parent = gate.check("buyer", "pay", 50, "USD", "office-supplies")
        self.assertEqual(parent.decision, "stopped")

    def test_stopping_helper_does_not_stop_parent(self) -> None:
        gate, _ = make_gate(self.root)
        gate.stop("owner", agent_id="buyer-helper")
        helper = gate.check("buyer-helper", "pay", 50, "USD", "office-supplies")
        self.assertEqual(helper.decision, "stopped")
        parent = gate.check("buyer", "pay", 50, "USD", "office-supplies")
        self.assertEqual(parent.verdict, "GO")


if __name__ == "__main__":
    unittest.main()
