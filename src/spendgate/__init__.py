"""hivibes-spendgate: a framework-agnostic safety harness for agent tool calls."""

from spendgate.adapter import GateAdapter, SpendAdapter, SpendNotAllowed, SpendRequest
from spendgate.engine import Decision, GateError, SpendGate
from spendgate.harness import SafetyHarness, ToolCall, ToolNotAllowed, ToolResult

__version__ = "0.2.1"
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
    "__version__",
]
