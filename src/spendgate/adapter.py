"""Adapter interface payment code calls before money moves."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from spendgate.engine import Decision, SpendGate


@dataclass(frozen=True)
class SpendRequest:
    agent_id: str
    action: str
    amount_minor: int | None
    currency: str | None
    payee: str | None
    approval_id: str | None = None


class SpendAdapter(Protocol):
    """Payment code should call authorize() and spend only on GO."""

    def authorize(self, request: SpendRequest) -> Decision:
        ...


class GateAdapter:
    """Default adapter: ask the local gate, and refuse anything other than GO."""

    def __init__(
        self,
        gate: SpendGate,
        *,
        identity_tokens: dict[str, str] | None = None,
    ) -> None:
        """identity_tokens maps each agent id to the token the operator bound to it."""
        self.gate = gate
        self._identity_tokens = dict(identity_tokens or {})

    def authorize(self, request: SpendRequest) -> Decision:
        return self.gate.check(
            agent_id=request.agent_id,
            action=request.action,
            amount_minor=request.amount_minor,
            currency=request.currency,
            payee=request.payee,
            approval_id=request.approval_id,
            identity_token=self._identity_tokens.get(request.agent_id),
        )

    def require_go(self, request: SpendRequest) -> Decision:
        decision = self.authorize(request)
        if decision.verdict != "GO":
            raise SpendNotAllowed(decision)
        return decision


class SpendNotAllowed(RuntimeError):
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"{decision.verdict}: {decision.reason_code}")
        self.decision = decision
