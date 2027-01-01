"""Spend decision engine: caps, approval holds, STOP, and helper inheritance."""

from __future__ import annotations

import fcntl
import json
import os
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from spendgate.config import PAYEE_RE, ConfigError, GateConfig, load_config
from spendgate.log import (
    LogError,
    append_record,
    format_ts,
    log_path,
    parse_ts,
    utc_now,
    write_receipt_chain,
)
from spendgate.verify import verify_log
from spendgate.secrets import reject_sensitive_fields

Clock = Callable[[], datetime]

STATE_NAME = "state.json"
LOCK_NAME = "gate.lock"


@dataclass(frozen=True)
class Decision:
    verdict: str
    decision: str
    reason_code: str
    reason: str
    agent_id: str | None
    billing_agent_id: str | None
    action: str | None
    amount_minor: int | None
    currency: str | None
    payee: str | None
    hold_id: str | None
    warning: str | None
    record_id: str | None
    record_hash: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class GateError(ValueError):
    """Human command refused."""


def _empty_state() -> dict[str, Any]:
    return {
        "schema_version": "0.1",
        "global_stop": None,
        "agent_stops": {},
        "spends": [],
        "holds": {},
        "approved_payees": [],
    }


class SpendGate:
    """Local decision gate. Payment code calls check() before any spend."""

    def __init__(
        self,
        config_path: str | Path,
        state_dir: str | Path,
        clock: Clock | None = None,
    ) -> None:
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.clock = clock or utc_now

    def initialize(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        state_file = self.state_dir / STATE_NAME
        if not state_file.exists():
            self._write_state(_empty_state())
        log_file = log_path(self.state_dir)
        if not log_file.exists():
            log_file.write_text("", encoding="utf-8")

    def check(
        self,
        agent_id: str | None,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        approval_id: str | None = None,
        requested_daily_cap_minor: int | None = None,
        requested_monthly_cap_minor: int | None = None,
    ) -> Decision:
        """Return GO, ASK_HUMAN, or STOP. Never GO when a required fact is missing."""
        del requested_daily_cap_minor, requested_monthly_cap_minor
        try:
            with self._locked():
                return self._check_locked(
                    agent_id=agent_id,
                    action=action,
                    amount_minor=amount_minor,
                    currency=currency,
                    payee=payee,
                    approval_id=approval_id,
                )
        except (ConfigError, LogError, OSError, json.JSONDecodeError, ValueError) as exc:
            return self._fail_closed(agent_id, action, amount_minor, currency, payee, str(exc))

    def approve(self, hold_id: str, by: str) -> Decision:
        with self._locked():
            config = load_config(self.config_path)
            self._require_intact_log()
            state = self._read_state()
            self._require_named_human(by, config.approver_ids, "approve")
            hold = self._hold(state, hold_id)
            now = self.clock()
            if self._hold_expired(hold, now):
                hold["status"] = "expired"
                self._write_state(state)
                raise GateError("approval hold has expired")
            if hold["status"] != "pending":
                raise GateError(f"hold is {hold['status']}, not pending")
            if self._is_stopped(config, state, hold["agent_id"]):
                raise GateError("STOP is active; approve is refused")
            hold["status"] = "approved"
            hold["approved_by"] = by
            hold["approved_at"] = format_ts(now)
            record = self._log(
                config,
                decision="approved",
                reason_code="human_approved",
                agent_id=hold["agent_id"],
                billing_agent_id=hold["billing_agent_id"],
                action=hold["action"],
                amount_minor=hold["amount_minor"],
                currency=hold["currency"],
                payee=hold["payee"],
                hold_id=hold_id,
                actor_id=by,
                warning=None,
            )
            self._write_state(state)
            write_receipt_chain(self.state_dir, config.tenant_id)
            return self._decision_from_record(record, verdict="ASK_HUMAN")

    def decline(self, hold_id: str, by: str) -> Decision:
        with self._locked():
            config = load_config(self.config_path)
            self._require_intact_log()
            state = self._read_state()
            self._require_named_human(by, config.approver_ids, "decline")
            hold = self._hold(state, hold_id)
            if hold["status"] not in {"pending", "approved"}:
                raise GateError(f"hold is {hold['status']} and cannot be declined")
            hold["status"] = "declined"
            hold["declined_by"] = by
            hold["declined_at"] = format_ts(self.clock())
            record = self._log(
                config,
                decision="declined",
                reason_code="human_declined",
                agent_id=hold["agent_id"],
                billing_agent_id=hold["billing_agent_id"],
                action=hold["action"],
                amount_minor=hold["amount_minor"],
                currency=hold["currency"],
                payee=hold["payee"],
                hold_id=hold_id,
                actor_id=by,
                warning=None,
            )
            self._write_state(state)
            write_receipt_chain(self.state_dir, config.tenant_id)
            return self._decision_from_record(record, verdict="STOP")

    def stop(self, by: str, agent_id: str | None = None, reason: str = "human_stop") -> Decision:
        with self._locked():
            config = load_config(self.config_path)
            self._require_intact_log()
            state = self._read_state()
            role = self._stop_role(by, config)
            now = format_ts(self.clock())
            entry = {"by": by, "role": role, "at": now, "reason": reason}
            if agent_id is None:
                state["global_stop"] = entry
                scope_agent = None
            else:
                if agent_id not in config.agents:
                    raise GateError(f"unknown agent {agent_id}")
                state["agent_stops"][agent_id] = entry
                scope_agent = agent_id
            record = self._log(
                config,
                decision="stopped",
                reason_code="stop_engaged",
                agent_id=scope_agent,
                billing_agent_id=None,
                action="stop",
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                actor_id=by,
                warning=None,
            )
            self._write_state(state)
            write_receipt_chain(self.state_dir, config.tenant_id)
            return self._decision_from_record(record, verdict="STOP")

    def restart(self, by: str, agent_id: str | None = None) -> Decision:
        with self._locked():
            config = load_config(self.config_path)
            self._require_intact_log()
            state = self._read_state()
            if by in config.backup_stopper_ids and by not in config.owner_ids:
                raise GateError("backup stopper can press STOP and cannot restart")
            self._require_named_human(by, config.owner_ids, "restart")
            if agent_id is None:
                if state.get("global_stop") is None:
                    raise GateError("gate is not stopped")
                state["global_stop"] = None
            else:
                if agent_id not in state.get("agent_stops", {}):
                    raise GateError(f"agent {agent_id} is not stopped")
                del state["agent_stops"][agent_id]
            record = self._log(
                config,
                decision="restarted",
                reason_code="owner_restart",
                agent_id=agent_id,
                billing_agent_id=None,
                action="restart",
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                actor_id=by,
                warning=None,
            )
            self._write_state(state)
            write_receipt_chain(self.state_dir, config.tenant_id)
            return self._decision_from_record(record, verdict="GO")

    def pending_holds(self) -> list[dict[str, Any]]:
        with self._locked():
            state = self._read_state()
            now = self.clock()
            pending = []
            for hold in state.get("holds", {}).values():
                if hold.get("status") == "pending" and not self._hold_expired(hold, now):
                    pending.append(dict(hold))
            pending.sort(key=lambda item: item["created_at"])
            return pending

    def status(self) -> dict[str, Any]:
        with self._locked():
            config = load_config(self.config_path)
            state = self._read_state()
            now = self.clock()
            usage = {}
            for agent_id, record in config.agents.items():
                if record.parent_id is None:
                    daily, monthly = self._usage(state, agent_id, now)
                    usage[agent_id] = {
                        "daily_spent_minor": daily,
                        "monthly_spent_minor": monthly,
                        "daily_cap_minor": config.daily_cap_minor,
                        "monthly_cap_minor": config.monthly_cap_minor,
                    }
            return {
                "global_stop": state.get("global_stop"),
                "agent_stops": state.get("agent_stops"),
                "auto_top_up": False,
                "auto_top_up_configured": config.auto_top_up,
                "usage": usage,
                "pending_holds": len(
                    [
                        hold
                        for hold in state.get("holds", {}).values()
                        if hold.get("status") == "pending" and not self._hold_expired(hold, now)
                    ]
                ),
            }

    def _check_locked(
        self,
        agent_id: str | None,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        approval_id: str | None,
    ) -> Decision:
        config = load_config(self.config_path)
        self._require_intact_log()
        state = self._read_state()
        now = self.clock()

        sensitive = reject_sensitive_fields(
            {
                "agent_id": agent_id or "",
                "action": action or "",
                "currency": currency or "",
                "payee": payee or "",
                "approval_id": approval_id or "",
            }
        )
        if sensitive:
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="rejected_secret_or_card",
                reason="request contained a secret or card number and was refused",
                agent_id=None,
                billing_agent_id=None,
                action=None,
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                actor_id=None,
                warning=None,
            )

        if self._global_stopped(state):
            return self._emit_stopped(
                config, state, agent_id, action, amount_minor, currency, payee, "global_stop"
            )

        if not agent_id or agent_id not in config.agents:
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="unknown_agent",
                reason="agent identity is missing or not configured",
                agent_id=agent_id if isinstance(agent_id, str) else None,
                billing_agent_id=None,
                action=action,
                amount_minor=amount_minor if isinstance(amount_minor, int) else None,
                currency=currency,
                payee=payee,
                hold_id=None,
                actor_id=None,
                warning=None,
            )

        if self._is_stopped(config, state, agent_id):
            return self._emit_stopped(
                config, state, agent_id, action, amount_minor, currency, payee, "agent_stop"
            )

        billing_agent_id = config.billing_agent(agent_id)
        missing = self._missing_fact(action, amount_minor, currency, payee)
        if missing:
            hold = self._open_hold(
                config,
                state,
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action or "",
                amount_minor=amount_minor if isinstance(amount_minor, int) else None,
                currency=currency,
                payee=payee,
                now=now,
                reason_code=missing,
            )
            return self._emit(
                config,
                state,
                verdict="ASK_HUMAN",
                decision="held_for_approval",
                reason_code=missing,
                reason="a required fact is missing, so the request is held and never allowed",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor if isinstance(amount_minor, int) else None,
                currency=currency,
                payee=payee,
                hold_id=hold["hold_id"],
                actor_id=None,
                warning=None,
            )

        assert isinstance(amount_minor, int)
        assert isinstance(action, str)
        assert isinstance(currency, str)
        assert isinstance(payee, str)

        if amount_minor <= 0:
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="invalid_amount",
                reason="amount must be a positive integer in minor currency units",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=None,
                actor_id=None,
                warning=None,
            )

        if currency != config.currency:
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="currency_mismatch",
                reason="request currency does not match the configured cap currency",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=None,
                actor_id=None,
                warning=None,
            )

        if not PAYEE_RE.match(payee):
            return self._emit(
                config,
                state,
                verdict="ASK_HUMAN",
                decision="held_for_approval",
                reason_code="invalid_payee",
                reason="payee is not a usable identifier, so the request is held",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=None,
                hold_id=self._open_hold(
                    config,
                    state,
                    agent_id=agent_id,
                    billing_agent_id=billing_agent_id,
                    action=action,
                    amount_minor=amount_minor,
                    currency=currency,
                    payee=None,
                    now=now,
                    reason_code="invalid_payee",
                )["hold_id"],
                actor_id=None,
                warning=None,
            )

        cap_block = self._cap_block(config, state, billing_agent_id, amount_minor, now)
        if cap_block:
            # v0.1 never raises a cap, even if auto_top_up is set true in config.
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="blocked_by_cap",
                reason_code=cap_block,
                reason="request would exceed a human-set cap",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=None,
                actor_id=None,
                warning=None,
            )

        if approval_id:
            return self._consume_approval(
                config,
                state,
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                approval_id=approval_id,
                now=now,
            )

        needs_approval, approval_reason = self._needs_approval(config, state, payee, amount_minor)
        if needs_approval:
            hold = self._open_hold(
                config,
                state,
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                now=now,
                reason_code=approval_reason,
            )
            return self._emit(
                config,
                state,
                verdict="ASK_HUMAN",
                decision="held_for_approval",
                reason_code=approval_reason,
                reason="a named human must approve or decline this request before money moves",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=hold["hold_id"],
                actor_id=None,
                warning=None,
            )

        return self._allow(
            config,
            state,
            agent_id=agent_id,
            billing_agent_id=billing_agent_id,
            action=action,
            amount_minor=amount_minor,
            currency=currency,
            payee=payee,
            hold_id=None,
            now=now,
        )

    def _consume_approval(
        self,
        config: GateConfig,
        state: dict[str, Any],
        *,
        agent_id: str,
        billing_agent_id: str,
        action: str,
        amount_minor: int,
        currency: str,
        payee: str,
        approval_id: str,
        now: datetime,
    ) -> Decision:
        hold = state.get("holds", {}).get(approval_id)
        if hold is None:
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="approval_not_found",
                reason="approval id is not known",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=approval_id,
                actor_id=None,
                warning=None,
            )
        if self._hold_expired(hold, now) or hold.get("status") == "expired":
            hold["status"] = "expired"
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="approval_expired",
                reason="approval code has expired",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=approval_id,
                actor_id=None,
                warning=None,
            )
        if hold.get("status") == "consumed":
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="approval_already_used",
                reason="approval code works once",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=approval_id,
                actor_id=None,
                warning=None,
            )
        if hold.get("status") == "declined":
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="declined",
                reason_code="human_declined",
                reason="a named human declined this request",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=approval_id,
                actor_id=hold.get("declined_by"),
                warning=None,
            )
        if hold.get("status") != "approved":
            return self._emit(
                config,
                state,
                verdict="ASK_HUMAN",
                decision="held_for_approval",
                reason_code="approval_pending",
                reason="approval is still waiting for a named human",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=approval_id,
                actor_id=None,
                warning=None,
            )
        if not self._hold_matches(hold, agent_id, action, amount_minor, currency, payee):
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="approval_mismatch",
                reason="approval does not match this request",
                agent_id=agent_id,
                billing_agent_id=billing_agent_id,
                action=action,
                amount_minor=amount_minor,
                currency=currency,
                payee=payee,
                hold_id=approval_id,
                actor_id=None,
                warning=None,
            )
        hold["status"] = "consumed"
        hold["consumed_at"] = format_ts(now)
        return self._allow(
            config,
            state,
            agent_id=agent_id,
            billing_agent_id=billing_agent_id,
            action=action,
            amount_minor=amount_minor,
            currency=currency,
            payee=payee,
            hold_id=approval_id,
            now=now,
        )

    def _allow(
        self,
        config: GateConfig,
        state: dict[str, Any],
        *,
        agent_id: str,
        billing_agent_id: str,
        action: str,
        amount_minor: int,
        currency: str,
        payee: str,
        hold_id: str | None,
        now: datetime,
    ) -> Decision:
        warning = self._warning(config, state, billing_agent_id, amount_minor, now)
        state["spends"].append(
            {
                "spend_id": "spd_" + uuid.uuid4().hex[:16],
                "agent_id": agent_id,
                "billing_agent_id": billing_agent_id,
                "amount_minor": amount_minor,
                "currency": currency,
                "payee": payee,
                "at": format_ts(now),
            }
        )
        if payee not in state["approved_payees"]:
            state["approved_payees"].append(payee)
        return self._emit(
            config,
            state,
            verdict="GO",
            decision="allowed",
            reason_code="within_policy",
            reason="request is within caps and approval rules",
            agent_id=agent_id,
            billing_agent_id=billing_agent_id,
            action=action,
            amount_minor=amount_minor,
            currency=currency,
            payee=payee,
            hold_id=hold_id,
            actor_id=None,
            warning=warning,
        )

    def _needs_approval(
        self, config: GateConfig, state: dict[str, Any], payee: str, amount_minor: int
    ) -> tuple[bool, str]:
        known = set(config.known_payees) | set(state.get("approved_payees", []))
        if payee not in known:
            return True, "new_payee"
        if amount_minor > config.approval_threshold_minor:
            return True, "amount_above_threshold"
        return False, ""

    def _cap_block(
        self,
        config: GateConfig,
        state: dict[str, Any],
        billing_agent_id: str,
        amount_minor: int,
        now: datetime,
    ) -> str | None:
        daily, monthly = self._usage(state, billing_agent_id, now)
        if daily + amount_minor > config.daily_cap_minor:
            return "daily_cap"
        if monthly + amount_minor > config.monthly_cap_minor:
            return "monthly_cap"
        return None

    def _warning(
        self,
        config: GateConfig,
        state: dict[str, Any],
        billing_agent_id: str,
        amount_minor: int,
        now: datetime,
    ) -> str | None:
        daily, monthly = self._usage(state, billing_agent_id, now)
        warnings: list[str] = []
        if (daily + amount_minor) * 100 >= config.daily_cap_minor * config.warn_at_percent:
            warnings.append("daily_cap_warn")
        if (monthly + amount_minor) * 100 >= config.monthly_cap_minor * config.warn_at_percent:
            warnings.append("monthly_cap_warn")
        if not warnings:
            return None
        return ",".join(warnings)

    def _usage(self, state: dict[str, Any], billing_agent_id: str, now: datetime) -> tuple[int, int]:
        day = now.astimezone(timezone.utc).date()
        month = (day.year, day.month)
        daily = 0
        monthly = 0
        for spend in state.get("spends", []):
            if spend.get("billing_agent_id") != billing_agent_id:
                continue
            spent_at = parse_ts(spend["at"]).date()
            amount = int(spend["amount_minor"])
            if (spent_at.year, spent_at.month) == month:
                monthly += amount
            if spent_at == day:
                daily += amount
        return daily, monthly

    def _missing_fact(
        self,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
    ) -> str | None:
        if amount_minor is None:
            return "missing_amount"
        if not isinstance(amount_minor, int) or isinstance(amount_minor, bool):
            return "missing_amount"
        if not currency:
            return "missing_currency"
        if not payee:
            return "missing_payee"
        if not action:
            return "missing_action"
        return None

    def _open_hold(
        self,
        config: GateConfig,
        state: dict[str, Any],
        *,
        agent_id: str,
        billing_agent_id: str,
        action: str,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        now: datetime,
        reason_code: str,
    ) -> dict[str, Any]:
        fingerprint = (agent_id, action, amount_minor, currency, payee, reason_code)
        for hold in state["holds"].values():
            if hold.get("status") != "pending" or self._hold_expired(hold, now):
                continue
            existing = (
                hold.get("agent_id"),
                hold.get("action"),
                hold.get("amount_minor"),
                hold.get("currency"),
                hold.get("payee"),
                hold.get("reason_code"),
            )
            if existing == fingerprint:
                return hold
        hold_id = "hold_" + uuid.uuid4().hex[:16]
        hold = {
            "hold_id": hold_id,
            "status": "pending",
            "agent_id": agent_id,
            "billing_agent_id": billing_agent_id,
            "action": action,
            "amount_minor": amount_minor,
            "currency": currency,
            "payee": payee,
            "reason_code": reason_code,
            "created_at": format_ts(now),
            "expires_at": format_ts(now + timedelta(seconds=config.approval_ttl_seconds)),
            "approved_by": None,
            "declined_by": None,
        }
        state["holds"][hold_id] = hold
        return hold

    def _hold(self, state: dict[str, Any], hold_id: str) -> dict[str, Any]:
        hold = state.get("holds", {}).get(hold_id)
        if hold is None:
            raise GateError(f"unknown hold {hold_id}")
        return hold

    def _hold_expired(self, hold: dict[str, Any], now: datetime) -> bool:
        return now >= parse_ts(hold["expires_at"])

    def _hold_matches(
        self,
        hold: dict[str, Any],
        agent_id: str,
        action: str,
        amount_minor: int,
        currency: str,
        payee: str,
    ) -> bool:
        return (
            hold.get("agent_id") == agent_id
            and hold.get("action") == action
            and hold.get("amount_minor") == amount_minor
            and hold.get("currency") == currency
            and hold.get("payee") == payee
        )

    def _global_stopped(self, state: dict[str, Any]) -> bool:
        return state.get("global_stop") is not None

    def _is_stopped(self, config: GateConfig, state: dict[str, Any], agent_id: str) -> bool:
        if self._global_stopped(state):
            return True
        stops = state.get("agent_stops", {})
        try:
            chain = config.ancestors_inclusive(agent_id)
        except ConfigError:
            return True
        return any(item in stops for item in chain)

    def _stop_role(self, by: str, config: GateConfig) -> str:
        if by in config.owner_ids:
            return "owner"
        if by in config.backup_stopper_ids:
            return "backup"
        raise GateError("STOP requires a named owner or backup stopper")

    def _require_named_human(self, by: str, allowed: tuple[str, ...], action: str) -> None:
        if not by or by not in allowed:
            raise GateError(f"{action} requires a named human listed in config")

    def _emit_stopped(
        self,
        config: GateConfig,
        state: dict[str, Any],
        agent_id: str | None,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        reason_code: str,
    ) -> Decision:
        billing = None
        if isinstance(agent_id, str) and agent_id in config.agents:
            billing = config.billing_agent(agent_id)
        return self._emit(
            config,
            state,
            verdict="STOP",
            decision="stopped",
            reason_code=reason_code,
            reason="STOP is active; spend decisions fail closed",
            agent_id=agent_id if isinstance(agent_id, str) else None,
            billing_agent_id=billing,
            action=action,
            amount_minor=amount_minor if isinstance(amount_minor, int) else None,
            currency=currency,
            payee=payee,
            hold_id=None,
            actor_id=None,
            warning=None,
        )

    def _emit(
        self,
        config: GateConfig,
        state: dict[str, Any],
        *,
        verdict: str,
        decision: str,
        reason_code: str,
        reason: str,
        agent_id: str | None,
        billing_agent_id: str | None,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        hold_id: str | None,
        actor_id: str | None,
        warning: str | None,
    ) -> Decision:
        record = self._log(
            config,
            decision=decision,
            reason_code=reason_code,
            agent_id=agent_id,
            billing_agent_id=billing_agent_id,
            action=action,
            amount_minor=amount_minor,
            currency=currency,
            payee=payee,
            hold_id=hold_id,
            actor_id=actor_id,
            warning=warning,
        )
        self._write_state(state)
        write_receipt_chain(self.state_dir, config.tenant_id)
        result = self._decision_from_record(record, verdict=verdict)
        return Decision(
            verdict=result.verdict,
            decision=result.decision,
            reason_code=result.reason_code,
            reason=reason,
            agent_id=result.agent_id,
            billing_agent_id=result.billing_agent_id,
            action=result.action,
            amount_minor=result.amount_minor,
            currency=result.currency,
            payee=result.payee,
            hold_id=result.hold_id,
            warning=result.warning,
            record_id=result.record_id,
            record_hash=result.record_hash,
        )

    def _log(
        self,
        config: GateConfig,
        *,
        decision: str,
        reason_code: str,
        agent_id: str | None,
        billing_agent_id: str | None,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        hold_id: str | None,
        actor_id: str | None,
        warning: str | None,
    ) -> dict[str, Any]:
        record_id = "dec_" + uuid.uuid4().hex[:16]
        fields = {
            "record_id": record_id,
            "timestamp": format_ts(self.clock()),
            "decision": decision,
            "reason_code": reason_code,
            "agent_id": agent_id,
            "billing_agent_id": billing_agent_id,
            "action": action,
            "amount_minor": amount_minor,
            "currency": currency,
            "payee": payee,
            "hold_id": hold_id,
            "actor_id": actor_id,
            "warning": warning,
            "tenant_id": config.tenant_id,
        }
        return append_record(log_path(self.state_dir), fields)

    def _decision_from_record(self, record: dict[str, Any], verdict: str) -> Decision:
        return Decision(
            verdict=verdict,
            decision=record["decision"],
            reason_code=record["reason_code"],
            reason=record["reason_code"],
            agent_id=record.get("agent_id"),
            billing_agent_id=record.get("billing_agent_id"),
            action=record.get("action"),
            amount_minor=record.get("amount_minor"),
            currency=record.get("currency"),
            payee=record.get("payee"),
            hold_id=record.get("hold_id"),
            warning=record.get("warning"),
            record_id=record.get("record_id"),
            record_hash=record.get("record_hash"),
        )

    def _fail_closed(
        self,
        agent_id: str | None,
        action: str | None,
        amount_minor: int | None,
        currency: str | None,
        payee: str | None,
        detail: str,
    ) -> Decision:
        # Best-effort log. If logging also fails, still return STOP and never GO.
        record_id = None
        record_hash = None
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            config = None
            try:
                config = load_config(self.config_path)
            except ConfigError:
                config = None
            tenant_id = config.tenant_id if config else "local"
            fields = {
                "record_id": "dec_" + uuid.uuid4().hex[:16],
                "timestamp": format_ts(self.clock()),
                "decision": "stopped",
                "reason_code": "fail_closed",
                "agent_id": agent_id if isinstance(agent_id, str) else None,
                "billing_agent_id": None,
                "action": action if isinstance(action, str) else None,
                "amount_minor": amount_minor if isinstance(amount_minor, int) else None,
                "currency": currency if isinstance(currency, str) else None,
                "payee": None,
                "hold_id": None,
                "actor_id": None,
                "warning": None,
                "tenant_id": tenant_id,
            }
            if reject_sensitive_fields(
                {"action": action or "", "currency": currency or "", "payee": payee or ""}
            ):
                fields["action"] = None
                fields["currency"] = None
            path = log_path(self.state_dir)
            if path.exists() and verify_log(path):
                raise LogError("decision log failed verification")
            record = append_record(path, fields)
            record_id = record["record_id"]
            record_hash = record["record_hash"]
        except Exception:
            pass
        return Decision(
            verdict="STOP",
            decision="stopped",
            reason_code="fail_closed",
            reason=f"gate failed closed: {detail}",
            agent_id=agent_id if isinstance(agent_id, str) else None,
            billing_agent_id=None,
            action=action if isinstance(action, str) else None,
            amount_minor=amount_minor if isinstance(amount_minor, int) else None,
            currency=currency if isinstance(currency, str) else None,
            payee=None,
            hold_id=None,
            warning=None,
            record_id=record_id,
            record_hash=record_hash,
        )

    def _require_intact_log(self) -> None:
        path = log_path(self.state_dir)
        if not path.exists():
            return
        errors = verify_log(path)
        if errors:
            raise LogError("decision log failed verification")

    def _read_state(self) -> dict[str, Any]:
        path = self.state_dir / STATE_NAME
        if not path.exists():
            raise LogError("state file is missing")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise LogError("state file is not an object")
        for key, default in _empty_state().items():
            data.setdefault(key, default)
        return data

    def _write_state(self, state: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / STATE_NAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_dir / LOCK_NAME
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
