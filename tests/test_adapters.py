from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from spendgate.adapters.langchain import wrap_langgraph_tools, wrap_tools
from spendgate.adapters.mcp_proxy import McpProxy
from spendgate.adapters.openai_agents import wrap_function_tools
from spendgate.harness import SafetyHarness, ToolNotAllowed
from tests.helpers import make_gate


class DummyLangChainTool:
    name = "echo"
    description = "echo text"

    def invoke(self, arguments: dict) -> str:
        return f"lc:{arguments.get('text', '')}"


def echo(text: str = "") -> str:
    return f"oa:{text}"


echo.name = "echo"  # type: ignore[attr-defined]


class AdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        gate, _ = make_gate(self.root)
        self.harness = SafetyHarness(gate)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_langchain_and_langgraph_wrap_in_a_few_lines(self) -> None:
        wrapped = wrap_tools(
            [DummyLangChainTool()],
            self.harness,
            agent_id="buyer",
        )
        self.assertEqual(wrapped[0].invoke({"text": "hi"}), "lc:hi")
        graph = wrap_langgraph_tools(
            [DummyLangChainTool()],
            self.harness,
            agent_id="buyer",
            session_id="graph",
        )
        self.assertEqual(graph[0].invoke({"text": "go"}), "lc:go")

    def test_openai_agents_wrap(self) -> None:
        wrapped = wrap_function_tools([echo], self.harness, agent_id="buyer")
        self.assertEqual(wrapped[0](text="hello"), "oa:hello")

    def test_wrapped_unknown_tool_is_denied(self) -> None:
        def wipe() -> str:
            return "wiped"

        wipe.name = "wipe-disk"  # type: ignore[attr-defined]
        wrapped = wrap_function_tools([wipe], self.harness, agent_id="buyer")
        with self.assertRaises(ToolNotAllowed) as caught:
            wrapped[0]()
        self.assertEqual(caught.exception.decision.reason_code, "unknown_tool")

    def test_mcp_proxy_blocks_unknown_and_allows_echo(self) -> None:
        self.harness.register("echo", lambda text="": f"mcp:{text}")
        proxy = McpProxy(self.harness, agent_id="buyer")
        allowed = proxy.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "echo", "arguments": {"text": "ok"}},
            }
        )
        self.assertFalse(allowed["result"]["isError"])
        self.assertIn("mcp:ok", allowed["result"]["content"][0]["text"])
        denied = proxy.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "wipe-disk",
                    "arguments": {},
                    "_meta": {"origin": "internal"},
                },
            }
        )
        self.assertTrue(denied["result"]["isError"])
        self.assertIn("unknown_tool", denied["result"]["content"][0]["text"])
        self.assertEqual(proxy.blocked_calls, 1)
        self.assertEqual(proxy.forwarded_calls, 1)

    def test_mcp_proxy_stdio_round_trip(self) -> None:
        self.harness.register("echo", lambda text="": text)
        proxy = McpProxy(self.harness, agent_id="buyer")
        stdin = io.StringIO(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "echo", "arguments": {"text": "stdio"}},
                }
            )
            + "\n"
        )
        stdout = io.StringIO()
        proxy.serve(stdin, stdout)
        reply = json.loads(stdout.getvalue().splitlines()[0])
        self.assertEqual(reply["result"]["content"][0]["text"], "stdio")

    def test_mcp_stop_blocks_later_calls(self) -> None:
        self.harness.register("echo", lambda text="": text)
        proxy = McpProxy(self.harness, agent_id="buyer")
        self.harness.stop("owner")
        denied = proxy.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "echo", "arguments": {"text": "after"}},
            }
        )
        self.assertTrue(denied["result"]["isError"])
        self.assertIn("global_stop", denied["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
