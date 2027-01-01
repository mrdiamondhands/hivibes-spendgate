from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.helpers import FrozenClock, allow_known, make_gate


class CapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_under_cap_is_go(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000)
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")
        self.assertEqual(decision.decision, "allowed")
        self.assertIsNone(decision.warning)

    def test_exactly_at_daily_cap_is_go(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000)
        allow_known(gate, 400)
        decision = gate.check("buyer", "pay", 600, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")
        self.assertEqual(decision.decision, "allowed")

    def test_one_minor_unit_over_daily_cap_is_blocked(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000)
        allow_known(gate, 1000)
        decision = gate.check("buyer", "pay", 1, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.decision, "blocked_by_cap")
        self.assertEqual(decision.reason_code, "daily_cap")

    def test_over_cap_is_stop(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000)
        decision = gate.check("buyer", "pay", 1001, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.decision, "blocked_by_cap")

    def test_warn_at_80_percent_is_go_with_warning(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000, warn_at_percent=80)
        decision = gate.check("buyer", "pay", 800, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")
        self.assertEqual(decision.warning, "daily_cap_warn")

    def test_just_under_80_percent_has_no_warning(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000, warn_at_percent=80)
        decision = gate.check("buyer", "pay", 799, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")
        self.assertIsNone(decision.warning)

    def test_monthly_cap_blocks_even_when_daily_cap_has_room(self) -> None:
        from datetime import datetime, timezone

        clock = FrozenClock(datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc))
        gate, clock = make_gate(
            self.root,
            clock=clock,
            daily_cap_minor=1000,
            monthly_cap_minor=1500,
            approval_threshold_minor=2000,
        )
        allow_known(gate, 1000)
        clock.advance(days=1)
        decision = gate.check("buyer", "pay", 501, "USD", "office-supplies")
        self.assertEqual(decision.decision, "blocked_by_cap")
        self.assertEqual(decision.reason_code, "monthly_cap")

    def test_daily_cap_resets_next_utc_day(self) -> None:
        clock = FrozenClock()
        gate, clock = make_gate(
            self.root,
            clock=clock,
            daily_cap_minor=1000,
            monthly_cap_minor=5000,
            approval_threshold_minor=2000,
        )
        allow_known(gate, 1000)
        blocked = gate.check("buyer", "pay", 1, "USD", "office-supplies")
        self.assertEqual(blocked.decision, "blocked_by_cap")
        clock.advance(days=1)
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")

    def test_monthly_cap_resets_next_utc_month(self) -> None:
        from datetime import datetime, timezone

        clock = FrozenClock(datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc))
        gate, clock = make_gate(
            self.root,
            clock=clock,
            daily_cap_minor=1000,
            monthly_cap_minor=1000,
            approval_threshold_minor=2000,
        )
        allow_known(gate, 1000)
        clock.advance(days=1)
        blocked = gate.check("buyer", "pay", 1, "USD", "office-supplies")
        self.assertEqual(blocked.reason_code, "monthly_cap")
        clock.moment = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "GO")

    def test_agent_cannot_raise_cap_through_check(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000)
        decision = gate.check(
            "buyer",
            "pay",
            1001,
            "USD",
            "office-supplies",
            requested_daily_cap_minor=999999,
            requested_monthly_cap_minor=999999,
        )
        self.assertEqual(decision.decision, "blocked_by_cap")
        self.assertFalse(hasattr(gate, "raise_cap"))
        self.assertFalse(hasattr(gate, "set_cap"))

    def test_auto_top_up_defaults_off_and_does_not_raise_caps(self) -> None:
        gate, _ = make_gate(self.root, daily_cap_minor=1000, monthly_cap_minor=5000, auto_top_up=True)
        status = gate.status()
        self.assertFalse(status["auto_top_up"])
        decision = gate.check("buyer", "pay", 1001, "USD", "office-supplies")
        self.assertEqual(decision.decision, "blocked_by_cap")

    def test_missing_amount_is_ask_human_never_go(self) -> None:
        gate, _ = make_gate(self.root)
        decision = gate.check("buyer", "pay", None, "USD", "office-supplies")
        self.assertEqual(decision.verdict, "ASK_HUMAN")
        self.assertEqual(decision.decision, "held_for_approval")
        self.assertEqual(decision.reason_code, "missing_amount")
        self.assertNotEqual(decision.verdict, "GO")


if __name__ == "__main__":
    unittest.main()
