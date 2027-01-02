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


HASH_RE = re.compile(r"^[0-9a-f]{64}$")
TOOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")


@dataclass(frozen=True)
class AgentRecord:
    agent_id: str
    parent_id: str | None


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    spend: bool


@dataclass(frozen=True)
class ScopeCap:
    scope_id: str
    daily_cap_minor: int
    monthly_cap_minor: int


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
    require_identity: bool = True
    identity_hashes: dict[str, str] | None = None
    deny_unknown_tools: bool = False
    tools: dict[str, ToolPolicy] | None = None
    max_steps_per_session: int | None = None
    max_identical_calls: int | None = None
    location_caps: dict[str, ScopeCap] | None = None
    client_caps: dict[str, ScopeCap] | None = None
    urgent_daily_cap_minor: int | None = None
    urgent_monthly_cap_minor: int | None = None
    urgent_lane_agent_ids: tuple[str, ...] = ()
    urgent_lane_tools: tuple[str, ...] = ()
    reviewer_ids: tuple[str, ...] = ()
    fleet_register: tuple[str, ...] = ()
    rollcall_interval_minutes: int = 15
    fleet_stop_timeout_seconds: int = 5

    def expected_fleet(self) -> tuple[str, ...]:
        if self.fleet_register:
            return self.fleet_register
        return tuple(self.agents)

    def urgent_lane_granted(self, agent_id: Any, action: Any) -> bool:
        """The urgent lane is granted only by operator config, never by the caller.

        A call is in the urgent lane when its agent id is listed in
        urgent_lane_agent_ids or its tool/action is listed in
        urgent_lane_tools. Both lists are empty by default.
        """
        if isinstance(agent_id, str) and agent_id in self.urgent_lane_agent_ids:
            return True
        if isinstance(action, str) and action in self.urgent_lane_tools:
            return True
        return False

    def identity_map(self) -> dict[str, str]:
        return dict(self.identity_hashes or {})

    def tool_map(self) -> dict[str, ToolPolicy]:
        return dict(self.tools or {})

    def location_map(self) -> dict[str, ScopeCap]:
        return dict(self.location_caps or {})

    def client_map(self) -> dict[str, ScopeCap]:
        return dict(self.client_caps or {})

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

    # Secure by default: identity checks are on unless the operator opts out
    # explicitly with "require_identity": false (for local tests and demos).
    require_identity = data.get("require_identity", True)
    if not isinstance(require_identity, bool):
        raise ConfigError("require_identity must be true or false")
    identity_hashes = _load_identity_hashes(data.get("identity_hashes", {}))
    if require_identity and not identity_hashes:
        raise ConfigError("require_identity needs identity_hashes for named people and agents")

    deny_unknown_tools = data.get("deny_unknown_tools", "tools" in data)
    if not isinstance(deny_unknown_tools, bool):
        raise ConfigError("deny_unknown_tools must be true or false")
    tools = _load_tools(data.get("tools", {}))

    max_steps = data.get("max_steps_per_session")
    if max_steps is not None:
        max_steps = _require_positive_int(max_steps, "max_steps_per_session")
    max_identical = data.get("max_identical_calls")
    if max_identical is not None:
        max_identical = _require_positive_int(max_identical, "max_identical_calls")

    location_caps = _load_scope_caps(data.get("location_caps", {}), "location_caps")
    client_caps = _load_scope_caps(data.get("client_caps", {}), "client_caps")

    urgent_daily = data.get("urgent_daily_cap_minor", daily_cap_minor)
    urgent_monthly = data.get("urgent_monthly_cap_minor", monthly_cap_minor)
    urgent_daily_cap_minor = _require_positive_int(urgent_daily, "urgent_daily_cap_minor")
    urgent_monthly_cap_minor = _require_positive_int(urgent_monthly, "urgent_monthly_cap_minor")
    if urgent_monthly_cap_minor < urgent_daily_cap_minor:
        raise ConfigError("urgent_monthly_cap_minor must be at least urgent_daily_cap_minor")

    urgent_lane_agent_ids = _require_id_list(
        data.get("urgent_lane_agent_ids", []), "urgent_lane_agent_ids", allow_empty=True
    )
    for lane_agent in urgent_lane_agent_ids:
        if lane_agent not in agents:
            raise ConfigError(f"urgent_lane_agent_ids lists unknown agent {lane_agent}")
    urgent_tools_raw = data.get("urgent_lane_tools", [])
    if not isinstance(urgent_tools_raw, list) or not all(
        isinstance(item, str) and item for item in urgent_tools_raw
    ):
        raise ConfigError("urgent_lane_tools must be a list of tool names")
    if len(set(urgent_tools_raw)) != len(urgent_tools_raw):
        raise ConfigError("urgent_lane_tools contains duplicates")
    urgent_lane_tools = tuple(urgent_tools_raw)

    reviewer_ids = _require_id_list(
        data.get("reviewer_ids", []), "reviewer_ids", allow_empty=True
    )
    overlap = set(reviewer_ids) & set(owner_ids)
    if overlap:
        raise ConfigError("reviewer_ids must be distinct from owner_ids")

    fleet_raw = data.get("fleet_register")
    if fleet_raw is None:
        fleet_register = tuple(agents)
    else:
        fleet_register = _require_id_list(fleet_raw, "fleet_register", allow_empty=True)
        for registered in fleet_register:
            if registered not in agents:
                raise ConfigError(f"fleet_register lists unknown agent {registered}")

    rollcall_interval = data.get("rollcall_interval_minutes", 15)
    if isinstance(rollcall_interval, bool) or not isinstance(rollcall_interval, int):
        raise ConfigError("rollcall_interval_minutes must be an integer")
    if rollcall_interval < 15 or rollcall_interval > 60:
        raise ConfigError("rollcall_interval_minutes must be between 15 and 60")

    fleet_timeout = data.get("fleet_stop_timeout_seconds", 5)
    if isinstance(fleet_timeout, bool) or not isinstance(fleet_timeout, int) or fleet_timeout < 0:
        raise ConfigError("fleet_stop_timeout_seconds must be a non-negative integer")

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
        require_identity=require_identity,
        identity_hashes=identity_hashes,
        deny_unknown_tools=deny_unknown_tools,
        tools=tools,
        max_steps_per_session=max_steps,
        max_identical_calls=max_identical,
        location_caps=location_caps,
        client_caps=client_caps,
        urgent_daily_cap_minor=urgent_daily_cap_minor,
        urgent_monthly_cap_minor=urgent_monthly_cap_minor,
        urgent_lane_agent_ids=urgent_lane_agent_ids,
        urgent_lane_tools=urgent_lane_tools,
        reviewer_ids=reviewer_ids,
        fleet_register=fleet_register,
        rollcall_interval_minutes=rollcall_interval,
        fleet_stop_timeout_seconds=fleet_timeout,
    )
    for agent_id in agents:
        config.billing_agent(agent_id)
    return config


def example_config() -> dict[str, Any]:
    """Return a starting config that requires identity.

    The identity hashes are placeholders. Replace them before use, or run
    'python3 -m spendgate init' to generate tokens and hashes.
    """
    return {
        "schema_version": "0.1",
        "tenant_id": "local",
        "owner_ids": ["owner"],
        "backup_stopper_ids": ["backup"],
        "approver_ids": ["owner"],
        "reviewer_ids": ["reviewer"],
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
        # Identity checks are required. Replace every placeholder hash before use.
        # Run 'python3 -m spendgate init' to create random tokens and their hashes,
        # or store spendgate.identity.hash_token(spendgate.identity.new_token())
        # for each person and agent. Set require_identity to False only for local
        # tests and demos.
        "require_identity": True,
        "identity_hashes": {
            "owner": "REPLACE_WITH_SHA256_HEX_OF_TOKEN",
            "backup": "REPLACE_WITH_SHA256_HEX_OF_TOKEN",
            "buyer": "REPLACE_WITH_SHA256_HEX_OF_TOKEN",
            "buyer-helper": "REPLACE_WITH_SHA256_HEX_OF_TOKEN",
            "reviewer": "REPLACE_WITH_SHA256_HEX_OF_TOKEN",
        },
        "deny_unknown_tools": True,
        "tools": {
            "pay": {"spend": True},
            "pay-invoice": {"spend": True},
            "search": {"spend": False},
            "echo": {"spend": False},
            "drill-action": {"spend": True},
        },
        "max_steps_per_session": 25,
        "max_identical_calls": 3,
        "location_caps": {},
        "client_caps": {},
        "urgent_daily_cap_minor": 1000,
        "urgent_monthly_cap_minor": 3000,
        "urgent_lane_agent_ids": [],
        "urgent_lane_tools": [],
        "fleet_register": ["buyer", "buyer-helper"],
        "rollcall_interval_minutes": 15,
        "fleet_stop_timeout_seconds": 5,
    }


def _load_identity_hashes(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("identity_hashes must be an object")
    hashes: dict[str, str] = {}
    for claimed_id, digest in raw.items():
        _require_id(claimed_id, "identity_hashes id")
        if not isinstance(digest, str) or not HASH_RE.match(digest):
            raise ConfigError(
                "identity_hashes values must be SHA-256 hex digests; replace any placeholder. "
                "Run 'python3 -m spendgate init', or use spendgate.identity.new_token() "
                "and spendgate.identity.hash_token(token)"
            )
        hashes[claimed_id] = digest
    return hashes


def _load_tools(raw: Any) -> dict[str, ToolPolicy]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("tools must be an object")
    tools: dict[str, ToolPolicy] = {}
    for name, record in raw.items():
        if not isinstance(name, str) or not TOOL_RE.match(name):
            raise ConfigError("tool names must be short identifiers")
        if record is True:
            tools[name] = ToolPolicy(name=name, spend=False)
            continue
        if not isinstance(record, dict):
            raise ConfigError(f"tool {name} must be an object")
        spend = record.get("spend", False)
        if not isinstance(spend, bool):
            raise ConfigError(f"tool {name} spend must be true or false")
        tools[name] = ToolPolicy(name=name, spend=spend)
    return tools


def _load_scope_caps(raw: Any, field: str) -> dict[str, ScopeCap]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{field} must be an object")
    caps: dict[str, ScopeCap] = {}
    for scope_id, record in raw.items():
        _require_id(scope_id, field)
        if not isinstance(record, dict):
            raise ConfigError(f"{field}.{scope_id} must be an object")
        daily = _require_positive_int(record.get("daily_cap_minor"), f"{field}.{scope_id}.daily_cap_minor")
        monthly = _require_positive_int(
            record.get("monthly_cap_minor"), f"{field}.{scope_id}.monthly_cap_minor"
        )
        if monthly < daily:
            raise ConfigError(f"{field}.{scope_id} monthly cap must be at least the daily cap")
        caps[scope_id] = ScopeCap(scope_id=scope_id, daily_cap_minor=daily, monthly_cap_minor=monthly)
    return caps
