"""spendgate v0.1: a local decision gate in front of agent spending."""

from spendgate.adapter import GateAdapter, SpendAdapter, SpendNotAllowed, SpendRequest
from spendgate.engine import Decision, GateError, SpendGate

__version__ = "0.1.0"
__all__ = [
    "Decision",
    "GateAdapter",
    "GateError",
    "SpendAdapter",
    "SpendGate",
    "SpendNotAllowed",
    "SpendRequest",
    "__version__",
]
