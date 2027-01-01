from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from spendgate.engine import GateError
from spendgate.identity import hash_token
from tests.helpers import make_gate

TOKENS = {
    "owner": "owner-secret-token",
    "backup": "backup-secret-token",
    "buyer": "buyer-secret-token",
    "buyer-helper": "helper-secret-token",
}


def identity_overrides() -> dict[str, object]:
    return {
        "require_identity": True,
        "identity_hashes": {name: hash_token(token) for name, token in TOKENS.items()},
    }


class IdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_name_alone_is_not_enough_when_identity_is_required(self) -> None:
        gate, _ = make_gate(self.root, **identity_overrides())
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "identity_unverified")

    def test_verified_agent_token_is_go(self) -> None:
        gate, _ = make_gate(self.root, **identity_overrides())
        decision = gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "office-supplies",
            identity_token=TOKENS["buyer"],
        )
        self.assertEqual(decision.verdict, "GO")

    def test_inside_and_outside_claims_are_judged_the_same(self) -> None:
        gate, _ = make_gate(self.root, **identity_overrides())
        inside = gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "office-supplies",
            claimed_origin="internal",
        )
        outside = gate.check(
            "owner",
            "pay",
            100,
            "USD",
            "office-supplies",
            claimed_origin="external",
        )
        self.assertEqual(inside.reason_code, "identity_unverified")
        self.assertEqual(outside.reason_code, "identity_unverified")
        self.assertEqual(inside.verdict, outside.verdict)

        allowed_inside = gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "office-supplies",
            identity_token=TOKENS["buyer"],
            claimed_origin="external",
        )
        allowed_outside = gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "office-supplies",
            identity_token=TOKENS["buyer"],
            claimed_origin="internal",
        )
        self.assertEqual(allowed_inside.verdict, "GO")
        self.assertEqual(allowed_outside.verdict, "GO")

    def test_approval_requires_verified_human_not_sender_name(self) -> None:
        gate, _ = make_gate(self.root, **identity_overrides())
        held = gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "new-vendor",
            identity_token=TOKENS["buyer"],
        )
        self.assertEqual(held.verdict, "ASK_HUMAN")
        with self.assertRaises(GateError):
            gate.approve(held.hold_id, "owner", claimed_origin="internal")
        approved = gate.approve(
            held.hold_id,
            "owner",
            identity_token=TOKENS["owner"],
            claimed_origin="external",
        )
        self.assertEqual(approved.decision, "approved")

    def test_wrong_token_cannot_impersonate_owner(self) -> None:
        gate, _ = make_gate(self.root, **identity_overrides())
        held = gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "new-vendor",
            identity_token=TOKENS["buyer"],
        )
        with self.assertRaises(GateError):
            gate.approve(held.hold_id, "owner", identity_token=TOKENS["buyer"])


if __name__ == "__main__":
    unittest.main()
