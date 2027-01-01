from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from spendgate.config import example_config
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
    data.update(overrides)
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
