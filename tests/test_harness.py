from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from spendgate.engine import GateError
from spendgate.harness import SafetyHarness, ToolCall
from spendgate.identity import hash_token
from tests.helpers import URGENT_LANE_AGENT, make_gate, two_person_restart, urgent_lane_agents
from tests.test_identity import TOKENS, identity_overrides


class HarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ran: list[str] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _harness(self, **overrides: object) -> SafetyHarness:
        gate, _ = make_gate(self.root, **overrides)
        harness = SafetyHarness(gate)
        harness.register("echo", lambda text="": self.ran.append(text) or text)
        harness.register("pay", lambda **kwargs: self.ran.append("pay") or "paid")
        return harness

    def test_stop_halts_agent_and_queued_work(self) -> None:
        harness = self._harness(
            agents=urgent_lane_agents(), urgent_lane_agent_ids=[URGENT_LANE_AGENT]
        )
        queued = harness.enqueue(
            ToolCall("buyer", "echo", {"text": "queued-normal"}, session_id="q1")
        )
        # The urgent job comes from an agent the operator placed in the urgent
        # lane. A caller-set urgent flag grants nothing.
        urgent = harness.enqueue(
            ToolCall(URGENT_LANE_AGENT, "echo", {"text": "queued-urgent"}, urgent=True, session_id="q2")
        )
        harness.stop("owner")
        snapshot = {job["job_id"]: job for job in harness.queue_snapshot()}
        self.assertEqual(snapshot[queued]["status"], "cancelled")
        self.assertEqual(snapshot[urgent]["status"], "queued")
        results = harness.drain()
        ran_texts = list(self.ran)
        self.assertNotIn("queued-normal", ran_texts)
        self.assertIn("queued-urgent", ran_texts)
        self.assertTrue(any(item.job_id == urgent and item.ran for item in results))
        blocked = harness.invoke(ToolCall("buyer", "echo", {"text": "after-stop"}))
        self.assertFalse(blocked.ran)
        self.assertEqual(blocked.decision.reason_code, "global_stop")

    def test_only_named_owner_can_restart(self) -> None:
        harness = self._harness()
        harness.stop("backup")
        with self.assertRaises(GateError):
            harness.restart("backup")
        with self.assertRaises(GateError):
            harness.restart("")
        two_person_restart(harness.gate)
        result = harness.invoke(ToolCall("buyer", "echo", {"text": "after-restart"}))
        self.assertTrue(result.ran)

    def test_urgent_spend_uses_separate_cap_during_stop(self) -> None:
        harness = self._harness(
            agents=urgent_lane_agents(),
            urgent_lane_agent_ids=[URGENT_LANE_AGENT],
            daily_cap_minor=1000,
            monthly_cap_minor=5000,
            urgent_daily_cap_minor=200,
            urgent_monthly_cap_minor=200,
            approval_threshold_minor=2000,
        )
        harness.stop("owner")
        blocked = harness.invoke(
            ToolCall(
                "buyer",
                "pay",
                {"amount_minor": 50, "currency": "USD", "payee": "office-supplies"},
                amount_minor=50,
                currency="USD",
                payee="office-supplies",
            )
        )
        self.assertFalse(blocked.ran)
        allowed = harness.invoke(
            ToolCall(
                URGENT_LANE_AGENT,
                "pay",
                {},
                amount_minor=50,
                currency="USD",
                payee="office-supplies",
                urgent=True,
            )
        )
        self.assertTrue(allowed.ran)
        over = harness.invoke(
            ToolCall(
                URGENT_LANE_AGENT,
                "pay",
                {},
                amount_minor=200,
                currency="USD",
                payee="office-supplies",
                urgent=True,
            )
        )
        self.assertFalse(over.ran)
        self.assertEqual(over.decision.reason_code, "urgent_daily_cap")

    def test_identical_call_loop_cap(self) -> None:
        harness = self._harness(max_identical_calls=3, max_steps_per_session=25)
        for _ in range(3):
            result = harness.invoke(
                ToolCall("buyer", "echo", {"text": "same"}, session_id="loop")
            )
            self.assertTrue(result.ran)
        blocked = harness.invoke(ToolCall("buyer", "echo", {"text": "same"}, session_id="loop"))
        self.assertFalse(blocked.ran)
        self.assertEqual(blocked.decision.reason_code, "loop_identical_calls")
        self.assertEqual(self.ran, ["same", "same", "same"])

    def test_max_steps_loop_cap(self) -> None:
        harness = self._harness(max_steps_per_session=2, max_identical_calls=10)
        self.assertTrue(harness.invoke(ToolCall("buyer", "echo", {"text": "a"}, session_id="s")).ran)
        self.assertTrue(harness.invoke(ToolCall("buyer", "echo", {"text": "b"}, session_id="s")).ran)
        blocked = harness.invoke(ToolCall("buyer", "echo", {"text": "c"}, session_id="s"))
        self.assertEqual(blocked.decision.reason_code, "loop_max_steps")
        self.assertFalse(blocked.ran)

    def test_location_and_client_caps(self) -> None:
        harness = self._harness(
            daily_cap_minor=10000,
            monthly_cap_minor=50000,
            approval_threshold_minor=2000,
            location_caps={"store-1": {"daily_cap_minor": 150, "monthly_cap_minor": 150}},
            client_caps={"acme": {"daily_cap_minor": 120, "monthly_cap_minor": 120}},
        )
        first = harness.gate.check(
            "buyer",
            "pay",
            100,
            "USD",
            "office-supplies",
            location_id="store-1",
            client_id="acme",
        )
        self.assertEqual(first.verdict, "GO")
        location_block = harness.gate.check(
            "buyer",
            "pay",
            60,
            "USD",
            "office-supplies",
            location_id="store-1",
            client_id="acme",
        )
        self.assertEqual(location_block.reason_code, "location_daily_cap")
        unknown = harness.gate.check(
            "buyer",
            "pay",
            10,
            "USD",
            "office-supplies",
            location_id="store-9",
            client_id="acme",
        )
        self.assertEqual(unknown.reason_code, "unknown_location")

    def test_identity_required_for_harness_invoke(self) -> None:
        harness = self._harness(**identity_overrides())
        denied = harness.invoke(
            ToolCall("buyer", "echo", {"text": "nope"}, claimed_origin="internal")
        )
        self.assertEqual(denied.decision.reason_code, "identity_unverified")
        allowed = harness.invoke(
            ToolCall(
                "buyer",
                "echo",
                {"text": "yes"},
                identity_token=TOKENS["buyer"],
                claimed_origin="external",
            )
        )
        self.assertTrue(allowed.ran)
        self.assertEqual(hash_token(TOKENS["buyer"]), hash_token("buyer-secret-token"))


if __name__ == "__main__":
    unittest.main()
