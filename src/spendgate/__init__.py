"""hivibes-spendgate: a framework-agnostic safety harness for agent tool calls."""

from spendgate.adapter import GateAdapter, SpendAdapter, SpendNotAllowed, SpendRequest
from spendgate.engine import Decision, GateError, SpendGate
from spendgate.harness import SafetyHarness, ToolCall, ToolNotAllowed, ToolResult
from spendgate.restart_auth import config_digest, sign_restart

__version__ = "0.3.0"
__all__ = [
    "Decision",
    "GateAdapter",
    "GateError",
    "SafetyHarness",
    "SpendAdapter",
    "SpendGate",
    "SpendNotAllowed",
    "SpendRequest",
    "ToolCall",
    "ToolNotAllowed",
    "ToolResult",
    "config_digest",
    "sign_restart",
    "__version__",
]
