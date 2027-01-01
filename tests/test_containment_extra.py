"""Regression tests: queued identity tokens are not persisted; MCP methods during STOP."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from spendgate.adapters.mcp_proxy import McpProxy
from spendgate.harness import SafetyHarness, ToolCall
from spendgate.identity import hash_token
from tests.helpers import make_gate

TOKENS = {"owner": "owner-secret-token", "buyer": "buyer-secret-token"}


class QueuedTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_queued_identity_token_is_not_written_to_state(self) -> None:
        gate, _ = make_gate(
            self.root,
            require_identity=True,
            identity_hashes={k: hash_token(v) for k, v in TOKENS.items()},
        )
        harness = SafetyHarness(gate)
        harness.register("echo", lambda text="": text)
        harness.enqueue(
            ToolCall("buyer", "echo", {"text": "q"}, identity_token=TOKENS["buyer"], session_id="q")
        )
        state_text = (self.root / "state" / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(TOKENS["buyer"], state_text)
        self.assertNotIn('"identity_token"', state_text)
        results = harness.drain()
        self.assertTrue(results[0].ran)

    def test_legacy_saved_token_is_scrubbed_and_job_fails_closed(self) -> None:
        gate, _ = make_gate(
            self.root,
            require_identity=True,
            identity_hashes={k: hash_token(v) for k, v in TOKENS.items()},
        )
        harness = SafetyHarness(gate)
        harness.register("echo", lambda text="": text)
        state_path = self.root / "state" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["queue"] = [
            {
                "job_id": "job_legacy",
                "status": "queued",
                "agent_id": "buyer",
                "tool": "echo",
                "arguments": {"text": "legacy"},
                "identity_token": TOKENS["buyer"],
                "session_id": "legacy",
            }
        ]
        state_path.write_text(json.dumps(state), encoding="utf-8")
        harness.queue_snapshot()
        self.assertNotIn(TOKENS["buyer"], state_path.read_text(encoding="utf-8"))
        # Simulate the legacy token still being present for a fresh harness drain.
        state["queue"][0]["identity_token"] = TOKENS["buyer"]
        state_path.write_text(json.dumps(state), encoding="utf-8")
        fresh = SafetyHarness(gate)
        fresh.register("echo", lambda text="": text)
        results = fresh.drain()
        self.assertFalse(results[0].ran)
        self.assertEqual(results[0].decision.reason_code, "identity_unverified")


class _FakeBackend:
    def __init__(self) -> None:
        self.stdin = self
        self.stdout = self
        self.sent: list[str] = []

    def write(self, data: str) -> None:
        self.sent.append(data)

    def flush(self) -> None:
        pass

    def readline(self) -> str:
        return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}) + "\n"


class McpMethodStopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        gate, _ = make_gate(self.root)
        self.harness = SafetyHarness(gate)
        self.backend = _FakeBackend()
        self.proxy = McpProxy(self.harness, agent_id="buyer", backend=self.backend)  # type: ignore[arg-type]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _send(self, method: str) -> dict | None:
        return self.proxy.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": {}})

    def test_other_methods_forward_when_not_stopped(self) -> None:
        reply = self._send("resources/read")
        assert reply is not None
        self.assertIn("result", reply)
        self.assertEqual(len(self.backend.sent), 1)

    def test_other_methods_are_refused_while_stopped(self) -> None:
        self.harness.stop("owner")
        for method in ("resources/read", "prompts/get", "sampling/createMessage", "completion/complete"):
            reply = self._send(method)
            assert reply is not None
            self.assertIn("error", reply, method)
        self.assertEqual(self.backend.sent, [])
        reply = self._send("tools/list")
        assert reply is not None
        self.assertIn("result", reply)
        self.assertEqual(len(self.backend.sent), 1)


if __name__ == "__main__":
    unittest.main()
