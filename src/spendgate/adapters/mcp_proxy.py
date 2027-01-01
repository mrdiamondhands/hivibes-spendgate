"""MCP proxy that sits in front of any MCP tool server.

The proxy speaks JSON-RPC over stdio. It does not require the ``mcp`` package.
``tools/call`` is authorized by the harness before the backend sees it.
Unknown tools are denied by default.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, TextIO

from spendgate.config import load_config
from spendgate.harness import SafetyHarness, ToolCall


# Methods that only read protocol or catalog state. While the proxy's agent is
# stopped, every other method is refused instead of being forwarded.
_FORWARD_WHILE_STOPPED = frozenset(
    {
        "initialize",
        "ping",
        "tools/list",
        "notifications/initialized",
        "notifications/cancelled",
        "notifications/progress",
    }
)


class McpProxy:
    def __init__(
        self,
        harness: SafetyHarness,
        *,
        agent_id: str,
        identity_token: str | None = None,
        session_id: str = "default",
        backend: subprocess.Popen[str] | None = None,
    ) -> None:
        self.harness = harness
        self.agent_id = agent_id
        self.identity_token = identity_token
        self.session_id = session_id
        self.backend = backend
        self.forwarded_calls = 0
        self.blocked_calls = 0

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        msg_id = message.get("id")
        if method == "tools/call":
            return self._handle_tool_call(message)
        if self.backend is not None and method not in _FORWARD_WHILE_STOPPED:
            if self._agent_stopped():
                if msg_id is None:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32000,
                        "message": f"STOP: {method} is not forwarded while this agent is stopped",
                    },
                }
        if self.backend is None:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "hivibes-spendgate-mcp-proxy", "version": "0.2.1"},
                    },
                }
            if method == "tools/list":
                tools = [
                    {"name": name, "description": f"harness-wrapped {name}", "inputSchema": {"type": "object"}}
                    for name in self.harness._tools
                ]
                return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools}}
            if msg_id is None:
                return None
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"method not found: {method}"},
            }
        return self._forward(message)

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        incoming = stdin or sys.stdin
        outgoing = stdout or sys.stdout
        for line in incoming:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                error = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
                outgoing.write(json.dumps(error) + "\n")
                outgoing.flush()
                continue
            reply = self.handle(message)
            if reply is not None:
                outgoing.write(json.dumps(reply) + "\n")
                outgoing.flush()

    def _agent_stopped(self) -> bool:
        """True when STOP covers this proxy's agent. Fails closed on errors."""
        try:
            status = self.harness.gate.status()
            if status.get("global_stop") is not None:
                return True
            stops = status.get("agent_stops") or {}
            if self.agent_id in stops:
                return True
            config = load_config(self.harness.gate.config_path)
            if self.agent_id in config.agents:
                return any(item in stops for item in config.ancestors_inclusive(self.agent_id))
            return False
        except Exception:
            return True

    def _handle_tool_call(self, message: dict[str, Any]) -> dict[str, Any]:
        msg_id = message.get("id")
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        meta = params.get("_meta") or {}
        claimed_origin = None
        if isinstance(meta, dict):
            claimed_origin = meta.get("origin") or meta.get("claimed_origin")
        call = ToolCall(
            agent_id=self.agent_id,
            tool=str(name or ""),
            arguments=arguments,
            identity_token=self.identity_token,
            claimed_origin=claimed_origin if isinstance(claimed_origin, str) else None,
            session_id=self.session_id,
            amount_minor=arguments.get("amount_minor") if isinstance(arguments.get("amount_minor"), int) else None,
            currency=arguments.get("currency") if isinstance(arguments.get("currency"), str) else None,
            payee=arguments.get("payee") if isinstance(arguments.get("payee"), str) else None,
            location_id=arguments.get("location_id") if isinstance(arguments.get("location_id"), str) else None,
            client_id=arguments.get("client_id") if isinstance(arguments.get("client_id"), str) else None,
            urgent=False,  # caller urgency is ignored; operator policy grants the urgent lane
        )
        if self.backend is not None:
            decision = self.harness.authorize(call)
            if decision.verdict != "GO":
                self.blocked_calls += 1
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": f"STOP {decision.reason_code}: {decision.reason}",
                            }
                        ],
                        "isError": True,
                    },
                }
            self.forwarded_calls += 1
            forwarded = self._forward(message)
            if forwarded is not None:
                return forwarded
        result = self.harness.invoke(call)
        if not result.allowed:
            self.blocked_calls += 1
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": f"STOP {result.decision.reason_code}: {result.decision.reason}",
                        }
                    ],
                    "isError": True,
                },
            }
        self.forwarded_calls += 1
        text = result.output if isinstance(result.output, str) else json.dumps(result.output)
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"content": [{"type": "text", "text": text}], "isError": False},
        }

    def _forward(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if self.backend is None or self.backend.stdin is None or self.backend.stdout is None:
            return None
        self.backend.stdin.write(json.dumps(message) + "\n")
        self.backend.stdin.flush()
        if message.get("id") is None:
            return None
        line = self.backend.stdout.readline()
        if not line:
            return {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32000, "message": "backend closed"},
            }
        return json.loads(line)


def start_backend(command: list[str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
