from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from spendgate.engine import GateError
from tests.helpers import make_gate


class ApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_new_payee_is_held(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        self.assertEqual(decision.verdict, "ASK_HUMAN")
        self.assertEqual(decision.decision, "held_for_approval")
        self.assertEqual(decision.reason_code, "new_payee")
        self.assertTrue(decision.hold_id)

    def test_amount_above_threshold_is_held(self) -> None:
        gate, _ = make_gate(self.root, approval_threshold_minor=2500)
        decision = gate.check("buyer", "pay", 2501, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "ASK_HUMAN")
        self.assertEqual(decision.reason_code, "amount_above_threshold")

    def test_amount_at_threshold_to_known_payee_is_go(self) -> None:
        gate, _ = make_gate(self.root, approval_threshold_minor=2500)
        decision = gate.check("buyer", "pay", 2500, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")

    def test_approve_then_code_works_once(self) -> None:
        gate, _ = make_gate(self.root)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        approved = gate.approve(held.hold_id, "owner")
        self.assertEqual(approved.decision, "approved")
        first = gate.check("buyer", "pay", 100, "USD", "new-vendor", approval_id=held.hold_id)
        self.assertEqual(first.verdict, "GO")
        self.assertEqual(first.decision, "allowed")
        second = gate.check("buyer", "pay", 100, "USD", "new-vendor", approval_id=held.hold_id)
        self.assertEqual(second.verdict, "STOP")
        self.assertEqual(second.reason_code, "approval_already_used")

    def test_decline_blocks_spend(self) -> None:
        gate, _ = make_gate(self.root)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        declined = gate.decline(held.hold_id, "owner")
        self.assertEqual(declined.decision, "declined")
        retry = gate.check("buyer", "pay", 100, "USD", "new-vendor", approval_id=held.hold_id)
        self.assertEqual(retry.verdict, "STOP")
        self.assertEqual(retry.decision, "declined")

    def test_approval_expires(self) -> None:
        gate, clock = make_gate(self.root, approval_ttl_seconds=60)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        gate.approve(held.hold_id, "owner")
        clock.advance(seconds=61)
        decision = gate.check("buyer", "pay", 100, "USD", "new-vendor", approval_id=held.hold_id)
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "approval_expired")

    def test_unnamed_or_unknown_human_cannot_approve(self) -> None:
        gate, _ = make_gate(self.root)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        with self.assertRaises(GateError):
            gate.approve(held.hold_id, "stranger")

    def test_pending_hold_cannot_spend(self) -> None:
        gate, _ = make_gate(self.root)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        retry = gate.check("buyer", "pay", 100, "USD", "new-vendor", approval_id=held.hold_id)
        self.assertEqual(retry.verdict, "ASK_HUMAN")
        self.assertEqual(retry.reason_code, "approval_pending")

    def test_approval_mismatch_is_refused(self) -> None:
        gate, _ = make_gate(self.root)
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        gate.approve(held.hold_id, "owner")
        decision = gate.check("buyer", "pay", 200, "USD", "new-vendor", approval_id=held.hold_id)
        self.assertEqual(decision.reason_code, "approval_mismatch")
        self.assertNotEqual(decision.verdict, "GO")


if __name__ == "__main__":
    unittest.main()
