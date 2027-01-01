from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from spendgate.log import log_path, read_records, receipt_chain_path
from spendgate.verify import verify_log, verify_receipt_chain
from tests.helpers import make_gate


class LogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed(self):
        gate, _ = make_gate(self.root)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        gate.approve(held.hold_id, "owner")
        gate.check("buyer", "pay", 100, "USD", "new-vendor", approval_id=held.hold_id)
        return gate

    def test_valid_chain_passes(self) -> None:
        self._seed()
        self.assertEqual(verify_log(log_path(self.root / "state")), [])
        self.assertEqual(verify_receipt_chain(receipt_chain_path(self.root / "state")), [])

    def test_each_required_decision_is_logged(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000)
        gate.check("buyer", "pay", 100, "USD", "office-supplies")
        gate.check("buyer", "pay", 1001, "USD", "office-supplies")
        held = gate.check("buyer", "pay", 100, "USD", "new-vendor")
        gate.approve(held.hold_id, "owner")
        held2 = gate.check("buyer", "pay", 50, "USD", "other-vendor")
        gate.decline(held2.hold_id, "owner")
        gate.stop("owner")
        gate.check("buyer", "pay", 10, "USD", "office-supplies")
        decisions = {record["decision"] for record in read_records(log_path(self.root / "state"))}
        for name in (
            "allowed",
            "blocked_by_cap",
            "held_for_approval",
            "approved",
            "declined",
            "stopped",
        ):
            self.assertIn(name, decisions)

    def test_tampered_field_fails(self) -> None:
        self._seed()
        path = log_path(self.root / "state")
        lines = path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["amount_minor"] = 999
        lines[0] = json.dumps(record)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        errors = verify_log(path)
        self.assertTrue(errors)
        self.assertTrue(any("record_hash" in error for error in errors))

    def test_deleted_middle_record_fails(self) -> None:
        self._seed()
        path = log_path(self.root / "state")
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 3)
        del lines[1]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        errors = verify_log(path)
        self.assertTrue(any("prev_hash" in error for error in errors))

    def test_reordered_records_fail(self) -> None:
        self._seed()
        path = log_path(self.root / "state")
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[0], lines[1] = lines[1], lines[0]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertTrue(verify_log(path))

    def test_secret_or_card_is_not_logged(self) -> None:
        gate, _ = make_gate(self.root)
        card = gate.check("buyer", "pay", 100, "USD", "4111111111111111")
        self.assertEqual(card.verdict, "STOP")
        self.assertEqual(card.reason_code, "rejected_secret_or_card")
        secret = gate.check("buyer", "pay with sk-abc123456789", 100, "USD", "office-supplies")
        self.assertEqual(secret.reason_code, "rejected_secret_or_card")
        text = log_path(self.root / "state").read_text(encoding="utf-8")
        self.assertNotIn("4111111111111111", text)
        self.assertNotIn("sk-abc123456789", text)
        self.assertEqual(verify_log(log_path(self.root / "state")), [])

    def test_tampered_receipt_fails(self) -> None:
        self._seed()
        path = receipt_chain_path(self.root / "state")
        chain = json.loads(path.read_text(encoding="utf-8"))
        chain["receipts"][0]["payload"]["amount_minor"] = 1
        path.write_text(json.dumps(chain), encoding="utf-8")
        self.assertTrue(verify_receipt_chain(path))


if __name__ == "__main__":
    unittest.main()
