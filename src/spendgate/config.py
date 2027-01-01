"""Load the human-edited spendgate config. Agents cannot raise caps through this module."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
PAYEE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@+-]{0,119}$")

# Minor-unit exponents for common currencies. Unknown codes use 2.
CURRENCY_EXPONENTS = {
    "BHD": 3,
    "BIF": 0,
    "CLP": 0,
    "DJF": 0,
    "GNF": 0,
    "ISK": 0,
    "JPY": 0,
    "KMF": 0,
    "KRW": 0,
    "KWD": 3,
    "OMR": 3,
    "PYG": 0,
    "RWF": 0,
    "UGX": 0,
    "VND": 0,
    "VUV": 0,
    "XAF": 0,
    "XOF": 0,
    "XPF": 0,
}


class ConfigError(ValueError):
    """Config file is missing or not usable. Callers must fail closed."""


@dataclass(frozen=True)
class AgentRecord:
    agent_id: str
    parent_id: str | None


@dataclass(frozen=True)
class GateConfig:
    tenant_id: str
    owner_ids: tuple[str, ...]
    backup_stopper_ids: tuple[str, ...]
    approver_ids: tuple[str, ...]
    currency: str
    daily_cap_minor: int
    monthly_cap_minor: int
    approval_threshold_minor: int
    approval_ttl_seconds: int
    warn_at_percent: int
    auto_top_up: bool
    known_payees: tuple[str, ...]
    agents: dict[str, AgentRecord]
    path: Path

    def currency_exponent(self) -> int:
        return CURRENCY_EXPONENTS.get(self.currency, 2)

    def billing_agent(self, agent_id: str) -> str:
        seen: set[str] = set()
        current = agent_id
        while True:
            if current in seen:
                raise ConfigError(f"agent parent cycle at {current}")
            seen.add(current)
            record = self.agents.get(current)
            if record is None:
                raise ConfigError(f"unknown agent {current}")
            if record.parent_id is None:
                return current
            current = record.parent_id

    def ancestors_inclusive(self, agent_id: str) -> tuple[str, ...]:
        chain: list[str] = []
        seen: set[str] = set()
        current = agent_id
        while True:
            if current in seen:
                raise ConfigError(f"agent parent cycle at {current}")
            seen.add(current)
            record = self.agents.get(current)
            if record is None:
                raise ConfigError(f"unknown agent {current}")
            chain.append(current)
            if record.parent_id is None:
                return tuple(chain)
            current = record.parent_id

    def descendants_inclusive(self, agent_id: str) -> tuple[str, ...]:
        if agent_id not in self.agents:
            raise ConfigError(f"unknown agent {agent_id}")
        found = [agent_id]
        changed = True
        while changed:
            changed = False
            for record in self.agents.values():
                if record.parent_id in found and record.agent_id not in found:
                    found.append(record.agent_id)
                    changed = True
        return tuple(found)


def _require_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise ConfigError(f"{field} must be a short identifier")
    return value


def _require_id_list(value: Any, field: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ConfigError(f"{field} must be a non-empty list of identifiers")
    ids = tuple(_require_id(item, field) for item in value)
    if len(set(ids)) != len(ids):
        raise ConfigError(f"{field} contains duplicates")
    return ids


def _require_nonneg_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"{field} must be a non-negative integer")
    return value


def _require_positive_int(value: Any, field: str) -> int:
    number = _require_nonneg_int(value, field)
    if number < 1:
        raise ConfigError(f"{field} must be a positive integer")
    return number


def load_config(path: str | Path) -> GateConfig:
    config_path = Path(path)
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config: {exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config must be a JSON object")

    tenant_id = _require_id(data.get("tenant_id", "local"), "tenant_id")
    owner_ids = _require_id_list(data.get("owner_ids"), "owner_ids")
    backup_stopper_ids = _require_id_list(
        data.get("backup_stopper_ids", []), "backup_stopper_ids", allow_empty=True
    )
    approver_ids = _require_id_list(data.get("approver_ids", list(owner_ids)), "approver_ids")
    currency = data.get("currency")
    if not isinstance(currency, str) or not CURRENCY_RE.match(currency):
        raise ConfigError("currency must be a 3-letter uppercase code")

    daily_cap_minor = _require_positive_int(data.get("daily_cap_minor"), "daily_cap_minor")
    monthly_cap_minor = _require_positive_int(data.get("monthly_cap_minor"), "monthly_cap_minor")
    if monthly_cap_minor < daily_cap_minor:
        raise ConfigError("monthly_cap_minor must be at least daily_cap_minor")
    approval_threshold_minor = _require_nonneg_int(
        data.get("approval_threshold_minor"), "approval_threshold_minor"
    )
    approval_ttl_seconds = _require_positive_int(
        data.get("approval_ttl_seconds", 900), "approval_ttl_seconds"
    )
    warn_at_percent = data.get("warn_at_percent", 80)
    if isinstance(warn_at_percent, bool) or not isinstance(warn_at_percent, int):
        raise ConfigError("warn_at_percent must be an integer")
    if warn_at_percent < 1 or warn_at_percent > 100:
        raise ConfigError("warn_at_percent must be between 1 and 100")

    auto_top_up = data.get("auto_top_up", False)
    if not isinstance(auto_top_up, bool):
        raise ConfigError("auto_top_up must be true or false")

    known_raw = data.get("known_payees", [])
    if not isinstance(known_raw, list):
        raise ConfigError("known_payees must be a list")
    known_payees: list[str] = []
    for item in known_raw:
        if not isinstance(item, str) or not PAYEE_RE.match(item):
            raise ConfigError("known_payees entries must be short payee identifiers")
        known_payees.append(item)

    agents_raw = data.get("agents")
    if not isinstance(agents_raw, dict) or not agents_raw:
        raise ConfigError("agents must be a non-empty object")
    agents: dict[str, AgentRecord] = {}
    for agent_id, record in agents_raw.items():
        _require_id(agent_id, "agent id")
        if not isinstance(record, dict):
            raise ConfigError(f"agent {agent_id} must be an object")
        parent_id = record.get("parent_id")
        if parent_id is not None:
            parent_id = _require_id(parent_id, f"agents.{agent_id}.parent_id")
        # Helper caps in config are ignored. Helpers spend from the parent cap.
        agents[agent_id] = AgentRecord(agent_id=agent_id, parent_id=parent_id)

    for record in agents.values():
        if record.parent_id is not None and record.parent_id not in agents:
            raise ConfigError(f"agent {record.agent_id} parent {record.parent_id} is not listed")

    config = GateConfig(
        tenant_id=tenant_id,
        owner_ids=owner_ids,
        backup_stopper_ids=backup_stopper_ids,
        approver_ids=approver_ids,
        currency=currency,
        daily_cap_minor=daily_cap_minor,
        monthly_cap_minor=monthly_cap_minor,
        approval_threshold_minor=approval_threshold_minor,
        approval_ttl_seconds=approval_ttl_seconds,
        warn_at_percent=warn_at_percent,
        auto_top_up=auto_top_up,
        known_payees=tuple(known_payees),
        agents=agents,
        path=config_path,
    )
    for agent_id in agents:
        config.billing_agent(agent_id)
    return config


def example_config() -> dict[str, Any]:
    return {
        "schema_version": "0.1",
        "tenant_id": "local",
        "owner_ids": ["owner"],
        "backup_stopper_ids": ["backup"],
        "approver_ids": ["owner"],
        "currency": "USD",
        "daily_cap_minor": 10000,
        "monthly_cap_minor": 50000,
        "approval_threshold_minor": 2500,
        "approval_ttl_seconds": 900,
        "warn_at_percent": 80,
        "auto_top_up": False,
        "known_payees": ["office-supplies"],
        "agents": {
            "buyer": {"parent_id": None},
            "buyer-helper": {"parent_id": "buyer"},
        },
    }
