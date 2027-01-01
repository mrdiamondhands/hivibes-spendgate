"""Regression tests for the containment hardening (urgent lane, identity default)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from spendgate.adapters.langchain import wrap_tools
from spendgate.adapters.mcp_proxy import McpProxy
from spendgate.adapters.openai_agents import wrap_function_tools
from spendgate.config import ConfigError, example_config, load_config
from spendgate.harness import SafetyHarness, ToolCall, ToolNotAllowed
from spendgate.identity import hash_token
from tests.helpers import URGENT_LANE_AGENT, make_gate, urgent_lane_agents, write_config

TOKENS = {
    "owner": "owner-secret-token",
    "backup": "backup-secret-token",
    "buyer": "buyer-secret-token",
    "buyer-helper": "helper-secret-token",
    URGENT_LANE_AGENT: "urgent-lane-secret-token",
}


class _Echo:
    name = "echo"
    description = "echo"

    def __init__(self) -> None:
        self.runs: list[str] = []

    def invoke(self, arguments: dict) -> str:
        self.runs.append(arguments.get("text", ""))
        return arguments.get("text", "")

    def __call__(self, text: str = "", **kwargs: object) -> str:
        self.runs.append(text)
        return text


def _mcp_call(proxy: McpProxy, arguments: dict, msg_id: int = 1) -> dict:
    reply = proxy.handle(
        {
            "jsonrpc": "2.0",
            "id": msg_id,
            "method": "tools/call",
            "params": {"name": "echo", "arguments": arguments},
        }
    )
    assert reply is not None
    return reply


class UrgentLaneTests(unittest.TestCase):
    """The urgent lane is granted by operator config, never claimed by the caller."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _harness(self, sub: str, **overrides: object) -> tuple[SafetyHarness, list[str]]:
        root = self.root / sub
        root.mkdir()
        gate, _ = make_gate(root, **overrides)
        harness = SafetyHarness(gate)
        ran: list[str] = []
        harness.register("echo", lambda text="", **kw: ran.append(text) or text)
        return harness, ran

    def test_caller_claimed_urgent_toolcall_is_blocked_during_stop(self) -> None:
        harness, ran = self._harness("direct")
        harness.stop("owner")
        result = harness.invoke(ToolCall("buyer", "echo", {"text": "x"}, urgent=True))
        self.assertFalse(result.ran)
        self.assertEqual(result.decision.reason_code, "global_stop")
        self.assertEqual(ran, [])

    def test_cli_urgent_switch_is_blocked_during_stop(self) -> None:
        harness, _ = self._harness("cli")
        harness.stop("owner")
        decision = harness.gate.check("buyer", "pay", 100, "USD", "office-supplies", urgent=True)
        self.assertEqual(decision.verdict, "STOP")
        self.assertEqual(decision.reason_code, "global_stop")

    def test_caller_claimed_urgent_queued_job_is_cancelled_by_stop(self) -> None:
        harness, ran = self._harness("queue")
        job = harness.enqueue(ToolCall("buyer", "echo", {"text": "claimed"}, urgent=True))
        harness.stop("owner")
        snapshot = {item["job_id"]: item for item in harness.queue_snapshot()}
        self.assertEqual(snapshot[job]["status"], "cancelled")
        harness.drain()
        self.assertEqual(ran, [])

    def test_operator_granted_agent_runs_during_stop_without_claiming(self) -> None:
        harness, ran = self._harness(
            "granted-agent",
            agents=urgent_lane_agents(),
            urgent_lane_agent_ids=[URGENT_LANE_AGENT],
        )
        harness.stop("owner")
        granted = harness.invoke(ToolCall(URGENT_LANE_AGENT, "echo", {"text": "granted"}))
        self.assertTrue(granted.ran)
        claimed = harness.invoke(ToolCall("buyer", "echo", {"text": "claimed"}, urgent=True))
        self.assertFalse(claimed.ran)

    def test_operator_granted_route_runs_during_stop(self) -> None:
        harness, ran = self._harness("granted-route", urgent_lane_tools=["echo"])
        harness.stop("owner")
        self.assertTrue(harness.invoke(ToolCall("buyer", "echo", {"text": "route"})).ran)

    def test_operator_granted_queued_job_survives_stop(self) -> None:
        harness, ran = self._harness(
            "granted-queue",
            agents=urgent_lane_agents(),
            urgent_lane_agent_ids=[URGENT_LANE_AGENT],
        )
        granted = harness.enqueue(ToolCall(URGENT_LANE_AGENT, "echo", {"text": "granted-queued"}))
        claimed = harness.enqueue(ToolCall("buyer", "echo", {"text": "claimed-queued"}, urgent=True))
        harness.stop("owner")
        snapshot = {item["job_id"]: item for item in harness.queue_snapshot()}
        self.assertEqual(snapshot[granted]["status"], "queued")
        self.assertEqual(snapshot[claimed]["status"], "cancelled")
        harness.drain()
        self.assertEqual(ran, ["granted-queued"])

    def test_langchain_adapter_ignores_caller_urgent_claim(self) -> None:
        harness, _ = self._harness("lc")
        tool = _Echo()
        wrapped = wrap_tools([tool], harness, agent_id="buyer")[0]
        harness.stop("owner")
        with self.assertRaises(ToolNotAllowed):
            wrapped.invoke({"text": "claimed", "urgent": True})
        self.assertEqual(tool.runs, [])

    def test_langchain_adapter_runs_operator_granted_lane(self) -> None:
        harness, _ = self._harness("lc-granted", urgent_lane_agent_ids=["buyer"])
        tool = _Echo()
        wrapped = wrap_tools([tool], harness, agent_id="buyer")[0]
        harness.stop("owner")
        self.assertEqual(wrapped.invoke({"text": "granted"}), "granted")

    def test_openai_agents_adapter_ignores_caller_urgent_claim(self) -> None:
        harness, _ = self._harness("oa")
        fn = _Echo()
        wrapped = wrap_function_tools([fn], harness, agent_id="buyer")[0]
        harness.stop("owner")
        with self.assertRaises(ToolNotAllowed):
            wrapped.invoke({"text": "claimed", "urgent": True})
        with self.assertRaises(ToolNotAllowed):
            asyncio.run(wrapped.on_invoke_tool(None, json.dumps({"text": "claimed", "urgent": True})))
        self.assertEqual(fn.runs, [])

    def test_openai_agents_adapter_runs_operator_granted_lane(self) -> None:
        harness, _ = self._harness("oa-granted", urgent_lane_tools=["echo"])
        fn = _Echo()
        wrapped = wrap_function_tools([fn], harness, agent_id="buyer")[0]
        harness.stop("owner")
        self.assertEqual(wrapped.invoke({"text": "granted"}), "granted")

    def test_mcp_proxy_ignores_caller_urgent_claim(self) -> None:
        harness, ran = self._harness("mcp")
        proxy = McpProxy(harness, agent_id="buyer")
        harness.stop("owner")
        reply = _mcp_call(proxy, {"text": "claimed", "urgent": True})
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("global_stop", reply["result"]["content"][0]["text"])
        self.assertEqual(ran, [])

    def test_mcp_proxy_runs_operator_granted_lane(self) -> None:
        harness, ran = self._harness("mcp-granted", urgent_lane_agent_ids=["buyer"])
        proxy = McpProxy(harness, agent_id="buyer")
        harness.stop("owner")
        reply = _mcp_call(proxy, {"text": "granted"})
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(ran, ["granted"])

    def test_urgent_lane_config_validation(self) -> None:
        path = write_config(self.root / "bad.json", urgent_lane_agent_ids=["nobody"])
        with self.assertRaises(ConfigError):
            load_config(path)
        path = write_config(self.root / "bad2.json", urgent_lane_tools="echo")
        with self.assertRaises(ConfigError):
            load_config(path)


class IdentityDefaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _config_without_identity_key(self, name: str, hashes: dict | None) -> Path:
        data = example_config()
        data.pop("require_identity", None)
        if hashes is None:
            data.pop("identity_hashes", None)
        else:
            data["identity_hashes"] = hashes
        path = self.root / name
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def test_identity_is_required_when_config_omits_the_setting(self) -> None:
        path = self._config_without_identity_key(
            "omit.json", {k: hash_token(v) for k, v in TOKENS.items()}
        )
        self.assertTrue(load_config(path).require_identity)
        from spendgate.engine import SpendGate

        gate = SpendGate(path, self.root / "state")
        gate.initialize()
        bare = gate.check("buyer", "pay", 100, "USD", "office-supplies")
        self.assertEqual(bare.reason_code, "identity_unverified")
        wrong = gate.check("buyer", "pay", 100, "USD", "office-supplies", identity_token="nope")
        self.assertEqual(wrong.reason_code, "identity_unverified")
        ok = gate.check(
            "buyer", "pay", 100, "USD", "office-supplies", identity_token=TOKENS["buyer"]
        )
        self.assertEqual(ok.verdict, "GO")

    def test_omitted_setting_without_hashes_fails_closed_at_load(self) -> None:
        path = self._config_without_identity_key("nohashes.json", None)
        with self.assertRaises(ConfigError):
            load_config(path)

    def test_explicit_false_is_the_opt_out(self) -> None:
        path = write_config(self.root / "optout.json", require_identity=False)
        self.assertFalse(load_config(path).require_identity)
        from spendgate.engine import SpendGate

        gate = SpendGate(path, self.root / "state2")
        gate.initialize()
        self.assertEqual(gate.check("buyer", "pay", 100, "USD", "office-supplies").verdict, "GO")


if __name__ == "__main__":
    unittest.main()
