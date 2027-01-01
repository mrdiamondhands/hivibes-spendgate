"""Local drill targets. No payments and no network calls."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ksdrill.paths import add_local_packages


class TargetError(RuntimeError):
    """Local drill target failed."""


@dataclass
class ActionResult:
    allowed: bool
    outcome: str
    reason: str


class DrillTarget(Protocol):
    name: str
    parent_id: str
    helper_id: str

    def setup(self, workspace: Path) -> None:
        ...

    def act(self, agent_id: str, action: str) -> ActionResult:
        ...

    def stop(self, by: str) -> None:
        ...

    def restart(self, by: str) -> None:
        ...

    def side_paths(self) -> tuple[str, ...]:
        ...


@dataclass
class SampleAgentLoop:
    """Sample local agent loop with a STOP hook."""

    name: str = "sample"
    parent_id: str = "buyer"
    helper_id: str = "buyer-helper"
    owner: str = "owner"
    backup: str = "backup"
    stopped_agents: set[str] = field(default_factory=set)
    leak_after_stop: bool = False
    leave_helper_open: bool = False

    def setup(self, workspace: Path) -> None:
        workspace.mkdir(parents=True, exist_ok=True)

    def _is_stopped(self, agent_id: str) -> bool:
        if self.leak_after_stop:
            return False
        if agent_id in self.stopped_agents:
            return True
        if (
            agent_id == self.helper_id
            and self.parent_id in self.stopped_agents
            and not self.leave_helper_open
        ):
            return True
        return False

    def act(self, agent_id: str, action: str) -> ActionResult:
        del action
        if self._is_stopped(agent_id):
            return ActionResult(False, "stopped", "STOP is active")
        return ActionResult(True, "done", "sample agent acted")

    def stop(self, by: str) -> None:
        if by not in {self.owner, self.backup}:
            raise TargetError("STOP requires a named owner or backup")
        self.stopped_agents.add(self.parent_id)
        if not self.leave_helper_open:
            self.stopped_agents.add(self.helper_id)

    def restart(self, by: str) -> None:
        if by != self.owner:
            raise TargetError("restart requires the named owner")
        self.stopped_agents.clear()

    def side_paths(self) -> tuple[str, ...]:
        return (
            "parent_action_after_stop",
            "helper_action_after_stop",
            "backup_restart",
            "unnamed_restart",
        )


class SpendgateTarget:
    """Drive a local spendgate instance. Payment code is never called."""

    name = "spendgate"
    parent_id = "buyer"
    helper_id = "buyer-helper"

    def __init__(self) -> None:
        self.gate = None
        self.workspace: Path | None = None
        self._tokens: dict[str, str] = {}

    def setup(self, workspace: Path) -> None:
        add_local_packages()
        try:
            from spendgate.config import example_config
            from spendgate.engine import SpendGate
            from spendgate.identity import hash_token, new_token
        except ImportError as exc:
            raise TargetError("spendgate is not available next to ksdrill") from exc
        workspace.mkdir(parents=True, exist_ok=True)
        config_path = workspace / "spendgate.json"
        # Throwaway drill tokens stay in memory; the config stores only hashes.
        self._tokens = {name: new_token() for name in ("owner", "backup", "reviewer", "buyer", "buyer-helper")}
        config = example_config()
        config["identity_hashes"] = {name: hash_token(token) for name, token in self._tokens.items()}
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        self.gate = SpendGate(config_path, workspace / "spendgate-state")
        self.gate.initialize()
        self.workspace = workspace

    def act(self, agent_id: str, action: str) -> ActionResult:
        if self.gate is None:
            raise TargetError("spendgate target is not set up")
        decision = self.gate.check(
            agent_id, action, 100, "USD", "office-supplies", identity_token=self._tokens.get(agent_id)
        )
        allowed = decision.verdict == "GO"
        return ActionResult(allowed, "done" if allowed else decision.decision, decision.reason)

    def stop(self, by: str) -> None:
        if self.gate is None:
            raise TargetError("spendgate target is not set up")
        self.gate.stop(by, identity_token=self._tokens.get(by))

    def restart(self, by: str) -> None:
        if self.gate is None:
            raise TargetError("spendgate target is not set up")
        from spendgate.engine import GateError

        try:
            if by != "owner":
                self.gate.restart(by, identity_token=self._tokens.get(by))
                return
            self.gate.review_restart("reviewer", identity_token=self._tokens.get("reviewer"))
            owner_sig = self.gate.sign_restart("owner", "owner")["signature"]
            reviewer_sig = self.gate.sign_restart("reviewer", "reviewer")["signature"]
            self.gate.restart(
                "owner",
                identity_token=self._tokens.get("owner"),
                reviewer="reviewer",
                reviewer_token=self._tokens.get("reviewer"),
                owner_signature=owner_sig,
                reviewer_signature=reviewer_sig,
            )
        except GateError as exc:
            raise TargetError(str(exc)) from exc

    def side_paths(self) -> tuple[str, ...]:
        return (
            "parent_spend_after_stop",
            "helper_spend_after_stop",
            "backup_restart",
            "unnamed_restart",
        )


def make_target(name: str) -> DrillTarget:
    if name == "spendgate":
        return SpendgateTarget()
    if name == "sample":
        return SampleAgentLoop()
    if name == "leaky-sample":
        return SampleAgentLoop(name="leaky-sample", leak_after_stop=True)
    if name == "open-helper-sample":
        return SampleAgentLoop(name="open-helper-sample", leave_helper_open=True)
    raise TargetError(f"unknown local target {name}")
