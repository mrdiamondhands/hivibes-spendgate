from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.helpers import make_gate


class AllowlistTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unknown_tool_is_denied_by_default(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.check("buyer", "shell", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "unknown_tool")

    def test_allowlisted_spend_tool_can_go(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")

    def test_non_spend_tool_does_not_need_amount(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.authorize_tool("buyer", "echo", arguments={"text": "hello"})
        self.assertEqual(decision.verdict, "GO")
        self.assertEqual(decision.decision, "allowed")

    def test_unknown_non_spend_tool_is_denied(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.authorize_tool("buyer", "wipe-disk")
        self.assertEqual(decision.reason_code, "unknown_tool")


if __name__ == "__main__":
    unittest.main()
