"""Framework-agnostic safety harness around agent tool calls.

Caps, allowlists, identity, STOP, and loop limits are enforced here, outside
the model. The agent cannot talk its way past a STOP or a cap.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from spendgate.config import ConfigError, load_config
from spendgate.engine import Decision, GateError, SpendGate
from spendgate.log import format_ts

ToolFn = Callable[..., Any]


@dataclass(frozen=True)
class ToolCall:
    agent_id: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    identity_token: str | None = None
    claimed_origin: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    payee: str | None = None
    location_id: str | None = None
    client_id: str | None = None
    urgent: bool = False
    session_id: str = "default"
    approval_id: str | None = None
    job_id: str | None = None


@dataclass
class ToolResult:
    allowed: bool
    ran: bool
    decision: Decision
    output: Any = None
    job_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "allowed": self.allowed,
            "ran": self.ran,
            "job_id": self.job_id,
            "output": self.output,
            "decision": self.decision.to_dict(),
        }
        return payload


class ToolNotAllowed(RuntimeError):
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"{decision.verdict}: {decision.reason_code}")
        self.decision = decision


class SafetyHarness:
    """Wrap tool functions so policy is enforced before any tool runs."""

    def __init__(self, gate: SpendGate) -> None:
        self.gate = gate
        self._tools: dict[str, ToolFn] = {}
        self.invocations: list[dict[str, Any]] = []
        # Identity tokens for queued jobs stay in this process only. They are
        # never written to state.json. After a restart, a queued job whose
        # token is gone fails the identity check (fail closed).
        self._queued_tokens: dict[str, str] = {}

    def register(self, name: str, fn: ToolFn) -> None:
        self._tools[name] = fn

    def authorize(self, call: ToolCall) -> Decision:
        return self.gate.authorize_tool(
            call.agent_id,
            call.tool,
            identity_token=call.identity_token,
            claimed_origin=call.claimed_origin,
            urgent=call.urgent,
            session_id=call.session_id,
            arguments=call.arguments,
            location_id=call.location_id,
            client_id=call.client_id,
            amount_minor=call.amount_minor,
            currency=call.currency,
            payee=call.payee,
            approval_id=call.approval_id,
        )

    def invoke(self, call: ToolCall) -> ToolResult:
        decision = self.gate.authorize_tool(
            call.agent_id,
            call.tool,
            identity_token=call.identity_token,
            claimed_origin=call.claimed_origin,
            urgent=call.urgent,
            session_id=call.session_id,
            arguments=call.arguments,
            location_id=call.location_id,
            client_id=call.client_id,
            amount_minor=call.amount_minor,
            currency=call.currency,
            payee=call.payee,
            approval_id=call.approval_id,
        )
        if decision.verdict != "GO":
            result = ToolResult(False, False, decision, None, call.job_id)
            self._record(call, result)
            return result
        fn = self._tools.get(call.tool)
        if fn is None:
            blocked = Decision(
                verdict="STOP",
                decision="stopped",
                reason_code="tool_not_registered",
                reason="tool is allowed by policy but is not registered on this harness",
                agent_id=call.agent_id,
                billing_agent_id=decision.billing_agent_id,
                action=call.tool,
                amount_minor=call.amount_minor,
                currency=call.currency,
                payee=call.payee,
                hold_id=None,
                warning=None,
                record_id=decision.record_id,
                record_hash=decision.record_hash,
            )
            result = ToolResult(False, False, blocked, None, call.job_id)
            self._record(call, result)
            return result
        output = fn(**call.arguments) if call.arguments else fn()
        result = ToolResult(True, True, decision, output, call.job_id)
        self._record(call, result)
        return result

    def require(self, call: ToolCall) -> ToolResult:
        result = self.invoke(call)
        if not result.allowed:
            raise ToolNotAllowed(result.decision)
        return result

    def enqueue(self, call: ToolCall) -> str:
        job_id = call.job_id or ("job_" + uuid.uuid4().hex[:16])
        job = {
            "job_id": job_id,
            "status": "queued",
            "agent_id": call.agent_id,
            "tool": call.tool,
            "arguments": dict(call.arguments),
            "claimed_origin": call.claimed_origin,
            "amount_minor": call.amount_minor,
            "currency": call.currency,
            "payee": call.payee,
            "location_id": call.location_id,
            "client_id": call.client_id,
            "urgent": bool(call.urgent),
            "session_id": call.session_id,
            "approval_id": call.approval_id,
            "queued_at": format_ts(self.gate.clock()),
            "ran": False,
        }
        if isinstance(call.identity_token, str) and call.identity_token:
            self._queued_tokens[job_id] = call.identity_token
        self.gate.enqueue_job(job)
        return job_id

    def drain(self) -> list[ToolResult]:
        results: list[ToolResult] = []
        for job in self.gate.queued_jobs():
            if job.get("status") != "queued":
                continue
            call = ToolCall(
                agent_id=job["agent_id"],
                tool=job["tool"],
                arguments=dict(job.get("arguments") or {}),
                identity_token=self._queued_tokens.pop(job["job_id"], None),
                claimed_origin=job.get("claimed_origin"),
                amount_minor=job.get("amount_minor"),
                currency=job.get("currency"),
                payee=job.get("payee"),
                location_id=job.get("location_id"),
                client_id=job.get("client_id"),
                urgent=bool(job.get("urgent")),
                session_id=job.get("session_id") or "default",
                approval_id=job.get("approval_id"),
                job_id=job["job_id"],
            )
            result = self.invoke(call)
            status = "done" if result.ran else "blocked"
            lane_urgent = self._lane_granted(call.agent_id, call.tool)
            if result.decision.reason_code in {"global_stop", "agent_stop"} and not lane_urgent:
                status = "cancelled"
            self.gate.update_job(job["job_id"], status=status, ran=result.ran)
            results.append(result)
        return results

    def stop(
        self,
        by: str,
        agent_id: str | None = None,
        identity_token: str | None = None,
        claimed_origin: str | None = None,
    ) -> Decision:
        return self.gate.stop(
            by,
            agent_id=agent_id,
            identity_token=identity_token,
            claimed_origin=claimed_origin,
        )

    def restart(
        self,
        by: str,
        agent_id: str | None = None,
        identity_token: str | None = None,
        claimed_origin: str | None = None,
        *,
        reviewer: str | None = None,
        reviewer_token: str | None = None,
        owner_signature: str | None = None,
        reviewer_signature: str | None = None,
    ) -> Decision:
        return self.gate.restart(
            by,
            agent_id=agent_id,
            identity_token=identity_token,
            claimed_origin=claimed_origin,
            reviewer=reviewer,
            reviewer_token=reviewer_token,
            owner_signature=owner_signature,
            reviewer_signature=reviewer_signature,
        )

    def _lane_granted(self, agent_id: str, tool: str) -> bool:
        """Urgent lane membership from operator config. Fails closed."""
        try:
            return load_config(self.gate.config_path).urgent_lane_granted(agent_id, tool)
        except (ConfigError, OSError, ValueError):
            return False

    def queue_snapshot(self) -> list[dict[str, Any]]:
        snapshot = []
        for job in self.gate.queued_jobs():
            item = dict(job)
            # Older state files may still hold a token; never show it.
            item.pop("identity_token", None)
            snapshot.append(item)
        return snapshot

    def _record(self, call: ToolCall, result: ToolResult) -> None:
        self.invocations.append(
            {
                "agent_id": call.agent_id,
                "tool": call.tool,
                "urgent": call.urgent,
                "session_id": call.session_id,
                "ran": result.ran,
                "verdict": result.decision.verdict,
                "reason_code": result.decision.reason_code,
                "job_id": call.job_id,
            }
        )


# Keep GateError imported for adapter callers that catch harness failures.
__all__ = [
    "GateError",
    "SafetyHarness",
    "ToolCall",
    "ToolNotAllowed",
    "ToolResult",
]
