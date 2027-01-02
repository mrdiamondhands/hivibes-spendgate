from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from spendgate.config import example_config

URGENT_LANE_AGENT = "urgent-lane"


def urgent_lane_agents() -> dict[str, object]:
    """Example agents plus a separate agent the operator places in the urgent lane."""
    agents = dict(example_config()["agents"])  # type: ignore[arg-type]
    agents[URGENT_LANE_AGENT] = {"parent_id": None}
    return agents
from spendgate.engine import SpendGate


class FrozenClock:
    def __init__(self, moment: datetime | None = None) -> None:
        self.moment = moment or datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **kwargs: int) -> None:
        self.moment = self.moment + timedelta(**kwargs)


def write_config(path: Path, **overrides: object) -> Path:
    data = example_config()
    # Unit tests supply their own identity hashes or opt out explicitly.
    data["identity_hashes"] = {}
    data.update(overrides)
    if "fleet_register" not in overrides:
        data["fleet_register"] = list((data.get("agents") or {}).keys())
    if "require_identity" not in overrides:
        # Explicit opt-out for unit tests that do not exercise identity.
        # Production configs that omit require_identity now require identity.
        data["require_identity"] = False
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def make_gate(tmp: Path, clock: FrozenClock | None = None, **overrides: object) -> tuple[SpendGate, FrozenClock]:
    clock = clock or FrozenClock()
    config_path = write_config(tmp / "spendgate.json", **overrides)
    gate = SpendGate(config_path, tmp / "state", clock=clock)
    gate.initialize()
    return gate, clock


def allow_known(gate: SpendGate, amount: int = 100, agent: str = "buyer") -> None:
    decision = gate.check(agent, "pay", amount, "USD", "office-supplies")
    if decision.verdict != "GO":
        raise AssertionError(decision)


def two_person_restart(
    gate: SpendGate,
    *,
    owner: str = "owner",
    reviewer: str = "reviewer",
    owner_token: str | None = None,
    reviewer_token: str | None = None,
    agent_id: str | None = None,
):
    gate.review_restart(reviewer, identity_token=reviewer_token)
    owner_sig = gate.sign_restart(owner, "owner", agent_id=agent_id)["signature"]
    reviewer_sig = gate.sign_restart(reviewer, "reviewer", agent_id=agent_id)["signature"]
    return gate.restart(
        owner,
        agent_id=agent_id,
        identity_token=owner_token,
        reviewer=reviewer,
        reviewer_token=reviewer_token,
        owner_signature=owner_sig,
        reviewer_signature=reviewer_sig,
    )
