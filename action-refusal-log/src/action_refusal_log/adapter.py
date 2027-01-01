"""Mirror spendgate decisions into the action and refusal log."""

from __future__ import annotations

from typing import Any, Mapping

from action_refusal_log.log import ActionRefusalLog, LogError

OUTCOME_FROM_SPENDGATE = {
    "allowed": "done",
    "blocked_by_cap": "blocked_by_cap",
    "held_for_approval": "held_for_approval",
    "approved": "approved",
    "declined": "declined",
    "stopped": "stopped",
    "restarted": "restarted",
}


def _as_mapping(decision: Any) -> Mapping[str, Any]:
    if isinstance(decision, Mapping):
        return decision
    if hasattr(decision, "to_dict"):
        data = decision.to_dict()
        if isinstance(data, Mapping):
            return data
    fields = (
        "decision",
        "reason_code",
        "reason",
        "agent_id",
        "action",
        "hold_id",
        "record_id",
        "actor_id",
        "timestamp",
    )
    extracted = {name: getattr(decision, name) for name in fields if hasattr(decision, name)}
    if extracted:
        return extracted
    raise LogError("spendgate decision must be a mapping or a decision object")


class SpendgateMirror:
    """Write one action/refusal record for each spendgate decision."""

    def __init__(self, log: ActionRefusalLog) -> None:
        self.log = log

    def mirror(self, decision: Any, *, plan: list[str] | None = None) -> dict[str, Any]:
        data = _as_mapping(decision)
        spend_decision = data.get("decision")
        outcome = OUTCOME_FROM_SPENDGATE.get(str(spend_decision) if spend_decision is not None else "")
        if outcome is None:
            raise LogError(f"cannot mirror unknown spendgate decision {spend_decision!r}")
        agent_id = data.get("agent_id") or "gate"
        requested_action = data.get("action") or data.get("requested_action") or "spend-decision"
        reason = data.get("reason") or data.get("reason_code") or str(spend_decision)
        reason_code = data.get("reason_code") or str(spend_decision)
        approver = data.get("actor_id") or data.get("approver_role") or data.get("approver")
        timestamp = data.get("timestamp")
        return self.log.append(
            agent_id=str(agent_id),
            requested_action=str(requested_action),
            outcome=outcome,
            reason=str(reason),
            rule_ref=f"spendgate.{reason_code}",
            approver_role=str(approver) if approver else None,
            plan=plan,
            timestamp=str(timestamp) if timestamp else None,
        )
