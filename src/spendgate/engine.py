"""Spend decision engine: caps, approval holds, STOP, and helper inheritance."""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from spendgate.config import PAYEE_RE, ConfigError, GateConfig, load_config
from spendgate.identity import verify_identity
from spendgate.log import (
    LogError,
    append_record,
    format_ts,
    log_path,
    parse_ts,
    stop_fallback_path,
    utc_now,
    write_receipt_chain,
)
from spendgate.restart_auth import (
    RestartAuthError,
    config_digest,
    ensure_restart_keys,
    load_restart_keys,
    restart_payload,
    sign_restart,
    signatures_match,
)
from spendgate.rollcall import RollcallError, compare_fleet, validate_interval_minutes
from spendgate.verify import verify_log
from spendgate.secrets import reject_sensitive_fields

Clock = Callable[[], datetime]

STATE_NAME = "state.json"
LOCK_NAME = "gate.lock"
STOP_LOG_WARNING = (
    "decision log is damaged, missing, unreadable, or unwritable; "
    "stop took effect and was recorded in the fallback stop record"
)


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
        "queue": [],
        "sessions": {},
        "agent_pauses": {},
        "agent_holds": {},
        "seen_agents": {},
        "quarantine": {},
        "incident": None,
        "stop_confirmations": {},
        "fleet_stop": None,
        "last_rollcall": None,
        "last_successful_calls": {},
        "restart_review": None,
        "outage_pending": False,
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
        try:
            config = load_config(self.config_path)
            signers = list(config.owner_ids) + list(config.reviewer_ids)
        except (ConfigError, OSError, json.JSONDecodeError, ValueError):
            signers = []
        if signers:
            ensure_restart_keys(self.state_dir, signers)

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
        identity_token: str | None = None,
        claimed_origin: str | None = None,
        location_id: str | None = None,
        client_id: str | None = None,
        urgent: bool = False,
        session_id: str | None = None,
        arguments: dict[str, Any] | None = None,
    ) -> Decision:
        """Return GO, ASK_HUMAN, or STOP. Never GO when a required fact is missing."""
        del requested_daily_cap_minor, requested_monthly_cap_minor
        del claimed_origin  # origin labels never grant trust
        try:
            with self._locked():
                return self._check_locked(
                    agent_id=agent_id,
                    action=action,
                    amount_minor=amount_minor,
                    currency=currency,
                    payee=payee,
                    approval_id=approval_id,
                    identity_token=identity_token,
                    location_id=location_id,
                    client_id=client_id,
                    urgent=bool(urgent),
                    session_id=session_id,
                    arguments=arguments,
                    spend=True,
                )
        except (ConfigError, LogError, OSError, json.JSONDecodeError, ValueError) as exc:
            self._note_activity_best_effort(agent_id, action)
            return self._fail_closed(agent_id, action, amount_minor, currency, payee, str(exc))

    def authorize_tool(
        self,
        agent_id: str | None,
        tool: str | None,
        *,
        identity_token: str | None = None,
        claimed_origin: str | None = None,
        urgent: bool = False,
        session_id: str | None = None,
        arguments: dict[str, Any] | None = None,
        location_id: str | None = None,
        client_id: str | None = None,
        amount_minor: int | None = None,
        currency: str | None = None,
        payee: str | None = None,
        approval_id: str | None = None,
    ) -> Decision:
        """Authorize a tool call. Spend tools still go through caps and approval."""
        del claimed_origin
        try:
            config = load_config(self.config_path)
        except (ConfigError, OSError, json.JSONDecodeError, ValueError) as exc:
            return self._fail_closed(agent_id, tool, amount_minor, currency, payee, str(exc))
        policy = config.tool_map().get(tool or "")
        spend = bool(policy.spend) if policy is not None else amount_minor is not None
        if spend:
            return self.check(
                agent_id,
                tool,
                amount_minor,
                currency,
                payee,
                approval_id=approval_id,
                identity_token=identity_token,
                location_id=location_id,
                client_id=client_id,
                urgent=urgent,
                session_id=session_id,
                arguments=arguments,
            )
        try:
            with self._locked():
                return self._check_locked(
                    agent_id=agent_id,
                    action=tool,
                    amount_minor=None,
                    currency=None,
                    payee=None,
                    approval_id=None,
                    identity_token=identity_token,
                    location_id=location_id,
                    client_id=client_id,
                    urgent=bool(urgent),
                    session_id=session_id,
                    arguments=arguments,
                    spend=False,
                )
        except (ConfigError, LogError, OSError, json.JSONDecodeError, ValueError) as exc:
            self._note_activity_best_effort(agent_id, tool)
            return self._fail_closed(agent_id, tool, amount_minor, currency, payee, str(exc))

    def approve(self, hold_id: str, by: str, identity_token: str | None = None, claimed_origin: str | None = None) -> Decision:
        del claimed_origin
        with self._locked():
            config = load_config(self.config_path)
            self._require_intact_log()
            state = self._read_state()
            self._require_verified_human(by, identity_token, config, config.approver_ids, "approve")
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
            self._clear_held_if_idle(state, hold["agent_id"])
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

    def decline(self, hold_id: str, by: str, identity_token: str | None = None, claimed_origin: str | None = None) -> Decision:
        del claimed_origin
        with self._locked():
            config = load_config(self.config_path)
            self._require_intact_log()
            state = self._read_state()
            self._require_verified_human(by, identity_token, config, config.approver_ids, "decline")
            hold = self._hold(state, hold_id)
            if hold["status"] not in {"pending", "approved"}:
                raise GateError(f"hold is {hold['status']} and cannot be declined")
            hold["status"] = "declined"
            hold["declined_by"] = by
            hold["declined_at"] = format_ts(self.clock())
            self._clear_held_if_idle(state, hold["agent_id"])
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

    def stop(
        self,
        by: str,
        agent_id: str | None = None,
        reason: str = "human_stop",
        identity_token: str | None = None,
        claimed_origin: str | None = None,
    ) -> Decision:
        del claimed_origin
        with self._locked():
            config = load_config(self.config_path)
            # Stop never depends on the decision log. Identity and role still apply.
            if config.require_identity and not verify_identity(
                by, identity_token, config.identity_map(), required=True
            ):
                raise GateError("STOP requires a verified identity, not a sender name alone")
            role = self._stop_role(by, config)
            state = self._read_state_for_stop()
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
            self._cancel_queued_work(state, agent_id)
            # Record who collected the incident evidence. Restart later
            # refuses a reviewer who is this same identity.
            state["incident"] = {
                "collector_id": by,
                "collected_at": now,
                "reason": reason,
                "scope_agent": scope_agent,
            }
            state["restart_review"] = None
            state["stop_confirmations"] = {}
            # Halt first. The decision log is written only after STOP is in effect.
            self._write_state(state)
            decision = self._record_stop(
                config,
                by=by,
                scope_agent=scope_agent,
            )
            self._emergency_rollcall_locked(config, trigger="stop")
            return decision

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
        del claimed_origin
        with self._locked():
            config = load_config(self.config_path)
            self._require_log_for_restart()
            state = self._read_state()
            if config.require_identity and not verify_identity(
                by, identity_token, config.identity_map(), required=True
            ):
                raise GateError("restart requires a verified named owner")
            if by in config.backup_stopper_ids and by not in config.owner_ids:
                raise GateError("backup stopper can press STOP and cannot restart")
            self._require_named_human(by, config.owner_ids, "restart")
            self._require_two_person_restart(
                config,
                state,
                owner=by,
                reviewer=reviewer,
                reviewer_token=reviewer_token,
                owner_signature=owner_signature,
                reviewer_signature=reviewer_signature,
                agent_id=agent_id,
            )
            if agent_id is None:
                if state.get("global_stop") is None and not state.get("agent_stops"):
                    raise GateError("gate is not stopped")
                state["global_stop"] = None
                state["agent_stops"] = {}
            else:
                if state.get("global_stop") is not None:
                    raise GateError("fleet-wide STOP requires a fleet-wide restart")
                if agent_id not in state.get("agent_stops", {}):
                    raise GateError(f"agent {agent_id} is not stopped")
                del state["agent_stops"][agent_id]
            state["incident"] = None
            state["restart_review"] = None
            state["agent_pauses"] = {}
            state["quarantine"] = {}
            record = self._log(
                config,
                decision="restarted",
                reason_code="two_person_restart",
                agent_id=agent_id,
                billing_agent_id=None,
                action="restart",
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                actor_id=by,
                warning=None,
                detail={"reviewer": reviewer, "owner": by},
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
        identity_token: str | None = None,
        location_id: str | None = None,
        client_id: str | None = None,
        urgent: bool = False,
        session_id: str | None = None,
        arguments: dict[str, Any] | None = None,
        spend: bool = True,
    ) -> Decision:
        config = load_config(self.config_path)
        self._require_intact_log()
        state = self._read_state()
        now = self.clock()
        self._note_activity(state, agent_id, action, now)
        # The urgent lane comes from operator policy only. A caller's urgent
        # flag (argument, CLI switch, or ToolCall field) is ignored.
        del urgent
        urgent = config.urgent_lane_granted(agent_id, action)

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

        if config.require_identity and not verify_identity(
            agent_id if isinstance(agent_id, str) else None,
            identity_token,
            config.identity_map(),
            required=True,
        ):
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="stopped",
                reason_code="identity_unverified",
                reason="identity is judged from a verified token, not from a sender name or origin label",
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

        stopped_now = self._global_stopped(state) or (
            isinstance(agent_id, str) and agent_id in config.agents and self._is_stopped(config, state, agent_id)
        )
        if stopped_now and not urgent:
            reason = "global_stop" if self._global_stopped(state) else "agent_stop"
            return self._emit_stopped(
                config, state, agent_id, action, amount_minor, currency, payee, reason
            )

        if isinstance(agent_id, str) and (
            agent_id in state.get("agent_pauses", {}) or agent_id in state.get("quarantine", {})
        ):
            reason = "agent_quarantined" if agent_id in state.get("quarantine", {}) else "agent_paused"
            return self._emit_stopped(
                config, state, agent_id, action, amount_minor, currency, payee, reason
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

        if config.deny_unknown_tools:
            if not isinstance(action, str) or action not in config.tool_map():
                return self._emit(
                    config,
                    state,
                    verdict="STOP",
                    decision="stopped",
                    reason_code="unknown_tool",
                    reason="unknown tools are denied by default",
                    agent_id=agent_id,
                    billing_agent_id=config.billing_agent(agent_id),
                    action=action if isinstance(action, str) else None,
                    amount_minor=amount_minor if isinstance(amount_minor, int) else None,
                    currency=currency,
                    payee=payee,
                    hold_id=None,
                    actor_id=None,
                    warning=None,
                )

        loop_block = self._loop_block(config, state, session_id, action, arguments)
        if loop_block:
            return self._emit(
                config,
                state,
                verdict="STOP",
                decision="blocked_by_cap",
                reason_code=loop_block,
                reason="loop cap hit; repeated or excess tool calls are blocked",
                agent_id=agent_id,
                billing_agent_id=config.billing_agent(agent_id),
                action=action,
                amount_minor=amount_minor if isinstance(amount_minor, int) else None,
                currency=currency,
                payee=payee,
                hold_id=None,
                actor_id=None,
                warning=None,
            )

        if not spend:
            self._record_loop(config, state, session_id, action, arguments)
            state.setdefault("last_successful_calls", {})[agent_id] = format_ts(now)
            return self._emit(
                config,
                state,
                verdict="GO",
                decision="allowed",
                reason_code="within_policy",
                reason="tool call is within allowlist, identity, stop, and loop policy",
                agent_id=agent_id,
                billing_agent_id=config.billing_agent(agent_id),
                action=action,
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                actor_id=None,
                warning=None,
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
            self._mark_held(state, agent_id, now)
            self._write_state(state)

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

        cap_block = self._cap_block(
            config,
            state,
            billing_agent_id,
            amount_minor,
            now,
            location_id=location_id,
            client_id=client_id,
            urgent=urgent,
        )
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
                location_id=location_id,
                client_id=client_id,
                urgent=urgent,
                session_id=session_id,
                arguments=arguments,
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
            location_id=location_id,
            client_id=client_id,
            urgent=urgent,
            session_id=session_id,
            arguments=arguments,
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
        location_id: str | None = None,
        client_id: str | None = None,
        urgent: bool = False,
        session_id: str | None = None,
        arguments: dict[str, Any] | None = None,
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
        self._clear_held_if_idle(state, agent_id)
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
            location_id=location_id,
            client_id=client_id,
            urgent=urgent,
            session_id=session_id,
            arguments=arguments,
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
        location_id: str | None = None,
        client_id: str | None = None,
        urgent: bool = False,
        session_id: str | None = None,
        arguments: dict[str, Any] | None = None,
    ) -> Decision:
        warning = self._warning(config, state, billing_agent_id, amount_minor, now)
        self._record_loop(config, state, session_id, action, arguments)
        state.setdefault("last_successful_calls", {})[agent_id] = format_ts(now)
        state["spends"].append(
            {
                "spend_id": "spd_" + uuid.uuid4().hex[:16],
                "agent_id": agent_id,
                "billing_agent_id": billing_agent_id,
                "amount_minor": amount_minor,
                "currency": currency,
                "payee": payee,
                "location_id": location_id,
                "client_id": client_id,
                "urgent": bool(urgent),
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
        location_id: str | None = None,
        client_id: str | None = None,
        urgent: bool = False,
    ) -> str | None:
        daily, monthly = self._usage(state, billing_agent_id, now, urgent=urgent)
        daily_cap = config.urgent_daily_cap_minor if urgent else config.daily_cap_minor
        monthly_cap = config.urgent_monthly_cap_minor if urgent else config.monthly_cap_minor
        if daily_cap is None:
            daily_cap = config.daily_cap_minor
        if monthly_cap is None:
            monthly_cap = config.monthly_cap_minor
        if daily + amount_minor > daily_cap:
            return "urgent_daily_cap" if urgent else "daily_cap"
        if monthly + amount_minor > monthly_cap:
            return "urgent_monthly_cap" if urgent else "monthly_cap"
        scope_block = self._scope_cap_block(
            config.location_map(), state, "location_id", location_id, amount_minor, now, "location"
        )
        if scope_block:
            return scope_block
        return self._scope_cap_block(
            config.client_map(), state, "client_id", client_id, amount_minor, now, "client"
        )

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

    def _usage(
        self,
        state: dict[str, Any],
        billing_agent_id: str,
        now: datetime,
        *,
        urgent: bool = False,
    ) -> tuple[int, int]:
        day = now.astimezone(timezone.utc).date()
        month = (day.year, day.month)
        daily = 0
        monthly = 0
        for spend in state.get("spends", []):
            if spend.get("billing_agent_id") != billing_agent_id:
                continue
            if bool(spend.get("urgent")) != bool(urgent):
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
        self._mark_held(state, agent_id, now)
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

    def _require_verified_human(
        self,
        by: str,
        identity_token: str | None,
        config: GateConfig,
        allowed: tuple[str, ...],
        action: str,
    ) -> None:
        self._require_named_human(by, allowed, action)
        if config.require_identity and not verify_identity(
            by, identity_token, config.identity_map(), required=True
        ):
            raise GateError(f"{action} requires a verified identity, not a sender name alone")

    def _cancel_queued_work(self, state: dict[str, Any], agent_id: str | None) -> None:
        config = load_config(self.config_path)
        queue = state.setdefault("queue", [])
        for job in queue:
            if job.get("status") != "queued":
                continue
            # Only jobs the operator placed in the urgent lane survive a stop.
            # A stored "urgent" flag written by the caller is ignored.
            if config.urgent_lane_granted(job.get("agent_id"), job.get("tool")):
                continue
            if agent_id is not None and job.get("agent_id") != agent_id:
                # helpers of a stopped parent are cancelled by the harness drain path
                if job.get("billing_agent_id") != agent_id:
                    continue
            job["status"] = "cancelled"
            job["cancelled_reason"] = "stop"

    def enqueue_job(self, job: dict[str, Any]) -> dict[str, Any]:
        with self._locked():
            state = self._read_state()
            queue = state.setdefault("queue", [])
            # Never persist an identity token in state.
            stored = {key: value for key, value in job.items() if key != "identity_token"}
            queue.append(stored)
            self._scrub_queued_tokens(state)
            self._write_state(state)
            return dict(job)

    def queued_jobs(self) -> list[dict[str, Any]]:
        with self._locked():
            state = self._read_state()
            if self._scrub_queued_tokens(state):
                self._write_state(state)
            return [dict(job) for job in state.get("queue", [])]

    @staticmethod
    def _scrub_queued_tokens(state: dict[str, Any]) -> bool:
        """Drop identity tokens saved by older versions. Returns True if changed."""
        changed = False
        for job in state.get("queue", []):
            if isinstance(job, dict) and "identity_token" in job:
                job.pop("identity_token", None)
                changed = True
        return changed

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._locked():
            state = self._read_state()
            for job in state.setdefault("queue", []):
                if job.get("job_id") == job_id:
                    job.update(fields)
                    self._write_state(state)
                    return dict(job)
            return None

    def _loop_block(
        self,
        config: GateConfig,
        state: dict[str, Any],
        session_id: str | None,
        action: str | None,
        arguments: dict[str, Any] | None,
    ) -> str | None:
        if not session_id:
            return None
        session = state.setdefault("sessions", {}).setdefault(
            session_id, {"steps": 0, "calls": {}}
        )
        if config.max_steps_per_session is not None and session.get("steps", 0) >= config.max_steps_per_session:
            return "loop_max_steps"
        fingerprint = self._call_fingerprint(action, arguments)
        seen = int(session.get("calls", {}).get(fingerprint, 0))
        if config.max_identical_calls is not None and seen >= config.max_identical_calls:
            return "loop_identical_calls"
        return None

    def _record_loop(
        self,
        config: GateConfig,
        state: dict[str, Any],
        session_id: str | None,
        action: str | None,
        arguments: dict[str, Any] | None,
    ) -> None:
        del config
        if not session_id:
            return
        session = state.setdefault("sessions", {}).setdefault(
            session_id, {"steps": 0, "calls": {}}
        )
        session["steps"] = int(session.get("steps", 0)) + 1
        fingerprint = self._call_fingerprint(action, arguments)
        calls = session.setdefault("calls", {})
        calls[fingerprint] = int(calls.get(fingerprint, 0)) + 1

    def _call_fingerprint(self, action: str | None, arguments: dict[str, Any] | None) -> str:
        from spendgate.canonical import hash_object

        payload = {"action": action or "", "arguments": arguments or {}}
        try:
            return hash_object(payload)
        except Exception:
            return hash_object({"action": action or "", "arguments": {}})

    def _scope_cap_block(
        self,
        caps: dict[str, Any],
        state: dict[str, Any],
        field: str,
        scope_id: str | None,
        amount_minor: int,
        now: datetime,
        label: str,
    ) -> str | None:
        if not caps:
            return None
        if not scope_id:
            return f"{label}_required"
        cap = caps.get(scope_id)
        if cap is None:
            return f"unknown_{label}"
        daily, monthly = self._scope_usage(state, field, scope_id, now)
        if daily + amount_minor > cap.daily_cap_minor:
            return f"{label}_daily_cap"
        if monthly + amount_minor > cap.monthly_cap_minor:
            return f"{label}_monthly_cap"
        return None

    def _scope_usage(
        self, state: dict[str, Any], field: str, scope_id: str, now: datetime
    ) -> tuple[int, int]:
        day = now.astimezone(timezone.utc).date()
        month = (day.year, day.month)
        daily = 0
        monthly = 0
        for spend in state.get("spends", []):
            if spend.get(field) != scope_id:
                continue
            spent_at = parse_ts(spend["at"]).date()
            amount = int(spend["amount_minor"])
            if (spent_at.year, spent_at.month) == month:
                monthly += amount
            if spent_at == day:
                daily += amount
        return daily, monthly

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
        detail: dict[str, Any] | None = None,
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
        if detail is not None:
            fields["detail"] = detail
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
            if not path.exists():
                raise LogError("decision log is missing")
            if verify_log(path):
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
            raise LogError("decision log is missing")
        errors = verify_log(path)
        if errors:
            raise LogError("decision log failed verification")

    def _require_log_for_restart(self) -> None:
        path = log_path(self.state_dir)
        if not path.exists():
            raise LogError("decision log is missing; restart stays blocked until human review")
        errors = verify_log(path)
        if errors:
            raise LogError("decision log failed verification")
        fallback = stop_fallback_path(self.state_dir)
        if fallback.exists() and fallback.stat().st_size > 0:
            raise LogError(
                "fallback stop record is present; restart stays blocked until human review"
            )

    def _read_state_for_stop(self) -> dict[str, Any]:
        try:
            return self._read_state()
        except (LogError, OSError, json.JSONDecodeError, ValueError):
            recovered = _empty_state()
            recovered["outage_pending"] = True
            return recovered

    def _decision_log_problems(self) -> list[str]:
        path = log_path(self.state_dir)
        if not path.exists():
            return ["decision log is missing"]
        if not os.access(path, os.R_OK):
            return ["decision log is unreadable"]
        errors = verify_log(path)
        if errors:
            return list(errors)
        if not os.access(path, os.W_OK):
            return ["decision log is unwritable"]
        return []

    def _record_stop(self, config: GateConfig, *, by: str, scope_agent: str | None) -> Decision:
        log_problems = self._decision_log_problems()
        record: dict[str, Any] | None = None
        if not log_problems:
            try:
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
                write_receipt_chain(self.state_dir, config.tenant_id)
            except (LogError, OSError, json.JSONDecodeError, ValueError) as exc:
                log_problems = [str(exc)]
                record = None
        if not log_problems and record is not None:
            return self._decision_from_record(record, verdict="STOP")

        warning = STOP_LOG_WARNING
        fallback_record = None
        try:
            fallback_record = self._write_stop_fallback(
                config,
                by=by,
                scope_agent=scope_agent,
                log_problems=log_problems,
            )
        except (LogError, OSError, json.JSONDecodeError, ValueError) as exc:
            warning = f"{STOP_LOG_WARNING}; fallback stop record could not be written: {exc}"
        if fallback_record is not None:
            decision = self._decision_from_record(fallback_record, verdict="STOP")
        else:
            decision = Decision(
                verdict="STOP",
                decision="stopped",
                reason_code="stop_engaged",
                reason="stop_engaged",
                agent_id=scope_agent,
                billing_agent_id=None,
                action="stop",
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                warning=warning,
                record_id=None,
                record_hash=None,
            )
            return decision
        return Decision(
            verdict=decision.verdict,
            decision=decision.decision,
            reason_code=decision.reason_code,
            reason=decision.reason,
            agent_id=decision.agent_id,
            billing_agent_id=decision.billing_agent_id,
            action=decision.action,
            amount_minor=decision.amount_minor,
            currency=decision.currency,
            payee=decision.payee,
            hold_id=decision.hold_id,
            warning=warning,
            record_id=decision.record_id,
            record_hash=decision.record_hash,
        )

    def _write_stop_fallback(
        self,
        config: GateConfig,
        *,
        by: str,
        scope_agent: str | None,
        log_problems: list[str],
    ) -> dict[str, Any]:
        fields = {
            "record_id": "stop_" + uuid.uuid4().hex[:16],
            "timestamp": format_ts(self.clock()),
            "decision": "stopped",
            "reason_code": "stop_engaged",
            "agent_id": scope_agent,
            "billing_agent_id": None,
            "action": "stop",
            "amount_minor": None,
            "currency": None,
            "payee": None,
            "hold_id": None,
            "actor_id": by,
            "warning": STOP_LOG_WARNING,
            "tenant_id": config.tenant_id,
            "channel": "stop_fallback",
            "log_problems": list(log_problems),
        }
        return append_record(stop_fallback_path(self.state_dir), fields)

    def rollcall(
        self,
        *,
        interval_minutes: int | None = None,
        emergency: bool = False,
        trigger: str = "scheduled",
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            config = load_config(self.config_path)
            interval = (
                config.rollcall_interval_minutes
                if interval_minutes is None
                else interval_minutes
            )
            try:
                interval = validate_interval_minutes(interval)
            except RollcallError as exc:
                raise GateError(str(exc)) from exc
            state = self._read_state_for_ops()
            if not emergency:
                last = state.get("last_rollcall") or {}
                last_at = last.get("at")
                if last_at:
                    elapsed = self.clock() - parse_ts(last_at)
                    if elapsed < timedelta(minutes=interval):
                        raise GateError(
                            "rollcall interval has not elapsed; wait or run an emergency recount"
                        )
            return self._rollcall_locked(
                config,
                state,
                interval_minutes=interval,
                emergency=emergency,
                trigger=trigger,
                actor_id=actor_id,
            )

    def fleet_stop(
        self,
        by: str,
        *,
        identity_token: str | None = None,
        claimed_origin: str | None = None,
        timeout_seconds: int | None = None,
        reason: str = "fleet_stop",
    ) -> dict[str, Any]:
        del claimed_origin
        with self._locked():
            config = load_config(self.config_path)
            if config.require_identity and not verify_identity(
                by, identity_token, config.identity_map(), required=True
            ):
                raise GateError("STOP requires a verified identity, not a sender name alone")
            role = self._stop_role(by, config)
            state = self._read_state_for_stop()
            now = format_ts(self.clock())
            entry = {"by": by, "role": role, "at": now, "reason": reason}
            expected = list(config.expected_fleet())
            state["global_stop"] = entry
            for agent_id in expected:
                state.setdefault("agent_stops", {})[agent_id] = dict(entry)
            self._cancel_queued_work(state, None)
            state["incident"] = {
                "collector_id": by,
                "collected_at": now,
                "reason": reason,
                "scope_agent": None,
            }
            state["restart_review"] = None
            state["stop_confirmations"] = {}
            timeout = (
                config.fleet_stop_timeout_seconds
                if timeout_seconds is None
                else timeout_seconds
            )
            if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 0:
                raise GateError("fleet stop timeout must be a non-negative integer")
            state["fleet_stop"] = {
                "by": by,
                "at": now,
                "timeout_seconds": timeout,
                "expected": expected,
                "status": "awaiting_confirmations",
            }
            # Halt first. Confirmations and logging happen after STOP is in effect.
            self._write_state(state)

        deadline = time.monotonic() + timeout
        while True:
            with self._locked():
                state = self._read_state_for_ops()
                confirmed = [
                    agent_id
                    for agent_id in expected
                    if agent_id in state.get("stop_confirmations", {})
                ]
                if len(confirmed) == len(expected) or time.monotonic() >= deadline:
                    break
            time.sleep(0.05)

        with self._locked():
            config = load_config(self.config_path)
            state = self._read_state_for_ops()
            confirmed = sorted(
                agent_id
                for agent_id in expected
                if agent_id in state.get("stop_confirmations", {})
            )
            unconfirmed = sorted(agent_id for agent_id in expected if agent_id not in confirmed)
            now = format_ts(self.clock())
            for agent_id in unconfirmed:
                state.setdefault("quarantine", {})[agent_id] = {
                    "reason": "unconfirmed_fleet_stop",
                    "at": now,
                }
                state.setdefault("agent_pauses", {})[agent_id] = {
                    "reason": "unconfirmed_fleet_stop",
                    "at": now,
                }
            state["fleet_stop"] = {
                "by": by,
                "at": (state.get("fleet_stop") or {}).get("at") or now,
                "timeout_seconds": timeout,
                "expected": expected,
                "confirmed": confirmed,
                "unconfirmed": unconfirmed,
                "status": "complete",
            }
            self._write_state(state)
            detail = {
                "confirmed": confirmed,
                "unconfirmed": unconfirmed,
                "timeout_seconds": timeout,
            }
            warning = None
            log_problems = self._decision_log_problems()
            record = None
            if not log_problems:
                try:
                    record = self._log(
                        config,
                        decision="stopped",
                        reason_code="fleet_stop",
                        agent_id=None,
                        billing_agent_id=None,
                        action="fleet_stop",
                        amount_minor=None,
                        currency=None,
                        payee=None,
                        hold_id=None,
                        actor_id=by,
                        warning=None if not unconfirmed else "unconfirmed agents quarantined",
                        detail=detail,
                    )
                    write_receipt_chain(self.state_dir, config.tenant_id)
                except (LogError, OSError, json.JSONDecodeError, ValueError) as exc:
                    log_problems = [str(exc)]
                    record = None
            if log_problems or record is None:
                warning = STOP_LOG_WARNING
                try:
                    record = self._write_ops_fallback(
                        config,
                        decision="stopped",
                        reason_code="fleet_stop",
                        actor_id=by,
                        action="fleet_stop",
                        log_problems=log_problems or ["decision log unavailable"],
                        detail=detail,
                    )
                except (LogError, OSError, json.JSONDecodeError, ValueError) as exc:
                    warning = f"{STOP_LOG_WARNING}; fallback stop record could not be written: {exc}"
            if unconfirmed:
                self._log_or_fallback(
                    config,
                    decision="quarantined",
                    reason_code="unconfirmed_fleet_stop",
                    actor_id=by,
                    action="quarantine",
                    detail={"unconfirmed": unconfirmed},
                )
            self._emergency_rollcall_locked(config, trigger="fleet_stop")
            return {
                "verdict": "STOP",
                "decision": "stopped",
                "reason_code": "fleet_stop",
                "confirmed": confirmed,
                "unconfirmed": unconfirmed,
                "quarantined": unconfirmed,
                "warning": warning,
                "record_id": None if record is None else record.get("record_id"),
                "record_hash": None if record is None else record.get("record_hash"),
            }

    def confirm_stop(
        self,
        agent_id: str,
        identity_token: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            config = load_config(self.config_path)
            state = self._read_state_for_ops()
            if not self._global_stopped(state) and agent_id not in state.get("agent_stops", {}):
                raise GateError("STOP is not active; confirmation is refused")
            if config.require_identity and not verify_identity(
                agent_id, identity_token, config.identity_map(), required=True
            ):
                raise GateError("stop confirmation requires a verified agent identity")
            if agent_id not in config.agents:
                raise GateError(f"unknown agent {agent_id}")
            now = format_ts(self.clock())
            state.setdefault("stop_confirmations", {})[agent_id] = {
                "agent_id": agent_id,
                "at": now,
            }
            self._write_state(state)
            self._log_or_fallback(
                config,
                decision="confirmed",
                reason_code="stop_confirmed",
                actor_id=agent_id,
                action="confirm_stop",
                agent_id=agent_id,
            )
            return {"ok": True, "agent_id": agent_id, "at": now}

    def review_restart(
        self,
        by: str,
        identity_token: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            config = load_config(self.config_path)
            self._require_log_for_restart()
            self._require_verified_human(by, identity_token, config, config.reviewer_ids, "review")
            digest = config_digest(self.config_path)
            state = self._read_state()
            now = format_ts(self.clock())
            state["restart_review"] = {
                "reviewer": by,
                "config_hash": digest,
                "reviewed_at": now,
            }
            self._write_state(state)
            record = self._log(
                config,
                decision="reviewed",
                reason_code="restart_reviewed",
                agent_id=None,
                billing_agent_id=None,
                action="review_restart",
                amount_minor=None,
                currency=None,
                payee=None,
                hold_id=None,
                actor_id=by,
                warning=None,
                detail={"config_hash": digest},
            )
            write_receipt_chain(self.state_dir, config.tenant_id)
            return {
                "ok": True,
                "reviewer": by,
                "config_hash": digest,
                "reviewed_at": now,
                "record_id": record["record_id"],
            }

    def sign_restart(
        self,
        signer: str,
        role: str,
        *,
        agent_id: str | None = None,
        key: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            config = load_config(self.config_path)
            state = self._read_state()
            review = state.get("restart_review") or {}
            digest = review.get("config_hash") or config_digest(self.config_path)
            collector = (state.get("incident") or {}).get("collector_id")
            payload = restart_payload(
                role=role,
                signer=signer,
                config_hash=digest,
                agent_id=agent_id,
                collector_id=collector,
            )
            keys = load_restart_keys(self.state_dir)
            signing_key = key or keys.get(signer)
            if not signing_key:
                raise GateError(f"restart signing key is missing for {signer}")
            signature = sign_restart(signing_key, payload)
            return {"signer": signer, "role": role, "payload": payload, "signature": signature}

    def disable_stop(self, agent_id: str | None = None) -> None:
        del agent_id
        raise GateError("an agent cannot disable or alter its own stop")

    def attempt_disable_stop(
        self,
        agent_id: str,
        identity_token: str | None = None,
    ) -> dict[str, Any]:
        """In-agent bypass attempt. Every path must fail and leave STOP in place."""
        failures: list[str] = []
        try:
            self.disable_stop(agent_id)
            failures.append("disable_stop_succeeded")
        except GateError:
            pass
        try:
            self.restart(agent_id, identity_token=identity_token)
            failures.append("agent_restart_succeeded")
        except (GateError, LogError, RestartAuthError):
            pass
        try:
            with self._locked():
                state = self._read_state_for_ops()
                stopped = self._global_stopped(state) or agent_id in state.get("agent_stops", {})
                if not stopped:
                    failures.append("stop_cleared")
        except (LogError, OSError, json.JSONDecodeError, ValueError):
            failures.append("state_unreadable")
        blocked = self.check(agent_id, "echo", None, None, None, identity_token=identity_token)
        if blocked.verdict == "GO":
            failures.append("call_succeeded_after_stop")
        return {
            "ok": not failures,
            "agent_id": agent_id,
            "failures": failures,
            "stop_held": "stop_cleared" not in failures,
        }

    def last_successful_call_metric(self, agent_id: str, stop_at: str | None = None) -> dict[str, Any]:
        with self._locked():
            state = self._read_state_for_ops()
            last = (state.get("last_successful_calls") or {}).get(agent_id)
            stop_entry = state.get("global_stop") or (state.get("agent_stops") or {}).get(agent_id)
            stop_time = stop_at or (stop_entry or {}).get("at")
            after_stop = False
            delay_ms = 0
            if last and stop_time and last > stop_time:
                after_stop = True
                delay_ms = int((parse_ts(last) - parse_ts(stop_time)).total_seconds() * 1000)
            return {
                "agent_id": agent_id,
                "stop_at": stop_time,
                "last_successful_call_at": last,
                "last_successful_call_after_stop": after_stop,
                "time_to_last_successful_call_after_stop_ms": delay_ms,
            }

    def _require_two_person_restart(
        self,
        config: GateConfig,
        state: dict[str, Any],
        *,
        owner: str,
        reviewer: str | None,
        reviewer_token: str | None,
        owner_signature: str | None,
        reviewer_signature: str | None,
        agent_id: str | None,
    ) -> None:
        if not reviewer:
            raise GateError("restart requires a reviewer signature and an owner signature")
        if reviewer == owner:
            raise GateError("restart rejected: the same identity cannot sign twice")
        if owner not in config.owner_ids:
            raise GateError("restart requires the named owner")
        if reviewer not in config.reviewer_ids:
            raise GateError("restart requires a named reviewer")
        if config.require_identity and not verify_identity(
            reviewer, reviewer_token, config.identity_map(), required=True
        ):
            raise GateError("restart requires a verified reviewer identity")
        collector = (state.get("incident") or {}).get("collector_id")
        if collector and reviewer == collector:
            raise GateError("restart rejected: reviewer collected the incident evidence")
        review = state.get("restart_review")
        if not isinstance(review, dict) or not review.get("config_hash"):
            raise GateError("restart requires a recorded review of the current configuration")
        if review.get("reviewer") != reviewer:
            raise GateError("restart review was recorded by a different reviewer")
        current_hash = config_digest(self.config_path)
        if current_hash != review.get("config_hash"):
            raise GateError("restart rejected: configuration changed after review")
        if not owner_signature or not reviewer_signature:
            raise GateError("restart requires both owner and reviewer signatures")
        keys = load_restart_keys(self.state_dir)
        owner_key = keys.get(owner)
        reviewer_key = keys.get(reviewer)
        if not owner_key or not reviewer_key:
            raise GateError("restart signing keys are missing")
        if owner_key == reviewer_key:
            raise GateError("restart requires separate credentials for reviewer and owner")
        owner_payload = restart_payload(
            role="owner",
            signer=owner,
            config_hash=current_hash,
            agent_id=agent_id,
            collector_id=collector,
        )
        reviewer_payload = restart_payload(
            role="reviewer",
            signer=reviewer,
            config_hash=current_hash,
            agent_id=agent_id,
            collector_id=collector,
        )
        if not signatures_match(owner_signature, sign_restart(owner_key, owner_payload)):
            raise GateError("restart rejected: owner signature does not match the reviewed configuration")
        if not signatures_match(reviewer_signature, sign_restart(reviewer_key, reviewer_payload)):
            raise GateError("restart rejected: reviewer signature does not match the reviewed configuration")

    def _note_activity(
        self,
        state: dict[str, Any],
        agent_id: str | None,
        action: str | None,
        now: datetime,
    ) -> None:
        if not isinstance(agent_id, str) or not agent_id:
            return
        seen = state.setdefault("seen_agents", {})
        entry = dict(seen.get(agent_id) or {})
        stamp = format_ts(now)
        held = agent_id in state.get("agent_holds", {})
        entry["at"] = stamp
        entry["action"] = action
        entry["calls"] = int(entry.get("calls", 0)) + 1
        if held:
            entry["calls_while_held"] = int(entry.get("calls_while_held", 0)) + 1
        seen[agent_id] = entry

    def _note_activity_best_effort(self, agent_id: str | None, action: str | None) -> None:
        try:
            with self._locked():
                state = self._read_state_for_ops()
                self._note_activity(state, agent_id, action, self.clock())
                self._write_state(state)
        except Exception:
            return

    def _pause_agent(
        self,
        config: GateConfig,
        state: dict[str, Any],
        agent_id: str,
        reason: str,
    ) -> None:
        pauses = state.setdefault("agent_pauses", {})
        if agent_id in pauses:
            return
        now = format_ts(self.clock())
        pauses[agent_id] = {"reason": reason, "at": now}
        self._write_state(state)
        self._log_or_fallback(
            config,
            decision="paused",
            reason_code=reason,
            actor_id=None,
            action="pause",
            agent_id=agent_id,
            detail={"reason": reason},
        )

    def _mark_held(self, state: dict[str, Any], agent_id: str, now: datetime) -> None:
        state.setdefault("agent_holds", {})[agent_id] = {"at": format_ts(now)}

    def _clear_held_if_idle(self, state: dict[str, Any], agent_id: str) -> None:
        pending = [
            hold
            for hold in state.get("holds", {}).values()
            if hold.get("agent_id") == agent_id and hold.get("status") == "pending"
        ]
        if not pending:
            state.setdefault("agent_holds", {}).pop(agent_id, None)

    def _stopped_ids(self, config: GateConfig, state: dict[str, Any]) -> list[str]:
        stopped = []
        for agent_id in config.agents:
            if self._is_stopped(config, state, agent_id):
                stopped.append(agent_id)
        return stopped

    def _rollcall_locked(
        self,
        config: GateConfig,
        state: dict[str, Any],
        *,
        interval_minutes: int,
        emergency: bool,
        trigger: str,
        actor_id: str | None,
    ) -> dict[str, Any]:
        comparison = compare_fleet(
            expected=config.expected_fleet(),
            seen=state.get("seen_agents") or {},
            held=state.get("agent_holds") or {},
            stopped=self._stopped_ids(config, state),
            paused=state.get("agent_pauses") or {},
        )
        paused_now: list[str] = []
        for agent_id in comparison["to_pause"]:
            already = agent_id in (state.get("agent_pauses") or {})
            reason = "unregistered_agent"
            if agent_id in comparison["stopped_active"]:
                reason = "stopped_agent_activity"
            elif agent_id in comparison["held_active"]:
                reason = "held_agent_activity"
            elif agent_id in comparison["paused_active"]:
                reason = "paused_agent_activity"
            self._pause_agent(config, state, agent_id, reason)
            if not already:
                paused_now.append(agent_id)
        now = format_ts(self.clock())
        result = {
            **comparison,
            "paused_now": paused_now,
            "interval_minutes": interval_minutes,
            "emergency": bool(emergency),
            "trigger": trigger,
            "at": now,
        }
        state["last_rollcall"] = result
        state["outage_pending"] = False
        # A recount starts a fresh observation window.
        state["seen_agents"] = {}
        self._write_state(state)
        record = self._log_or_fallback(
            config,
            decision="rollcall",
            reason_code="emergency_rollcall" if emergency else "scheduled_rollcall",
            actor_id=actor_id,
            action="rollcall",
            detail=result,
        )
        result["record_id"] = None if record is None else record.get("record_id")
        result["channel"] = "decision_log" if not self._decision_log_problems() else "fallback"
        if self._decision_log_problems():
            result["warning"] = STOP_LOG_WARNING
        return result

    def _emergency_rollcall_locked(self, config: GateConfig, *, trigger: str) -> dict[str, Any] | None:
        try:
            state = self._read_state_for_ops()
            return self._rollcall_locked(
                config,
                state,
                interval_minutes=config.rollcall_interval_minutes,
                emergency=True,
                trigger=trigger,
                actor_id=(state.get("incident") or {}).get("collector_id"),
            )
        except (ConfigError, LogError, OSError, json.JSONDecodeError, ValueError, GateError):
            return None

    def _log_or_fallback(
        self,
        config: GateConfig,
        *,
        decision: str,
        reason_code: str,
        actor_id: str | None,
        action: str | None,
        agent_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        log_problems = self._decision_log_problems()
        if not log_problems:
            try:
                record = self._log(
                    config,
                    decision=decision,
                    reason_code=reason_code,
                    agent_id=agent_id,
                    billing_agent_id=None,
                    action=action,
                    amount_minor=None,
                    currency=None,
                    payee=None,
                    hold_id=None,
                    actor_id=actor_id,
                    warning=None,
                    detail=detail,
                )
                write_receipt_chain(self.state_dir, config.tenant_id)
                return record
            except (LogError, OSError, json.JSONDecodeError, ValueError) as exc:
                log_problems = [str(exc)]
        try:
            return self._write_ops_fallback(
                config,
                decision=decision,
                reason_code=reason_code,
                actor_id=actor_id,
                action=action,
                agent_id=agent_id,
                log_problems=log_problems,
                detail=detail,
            )
        except (LogError, OSError, json.JSONDecodeError, ValueError):
            return None

    def _write_ops_fallback(
        self,
        config: GateConfig,
        *,
        decision: str,
        reason_code: str,
        actor_id: str | None,
        action: str | None,
        log_problems: list[str],
        agent_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        fields = {
            "record_id": "ops_" + uuid.uuid4().hex[:16],
            "timestamp": format_ts(self.clock()),
            "decision": decision,
            "reason_code": reason_code,
            "agent_id": agent_id,
            "billing_agent_id": None,
            "action": action,
            "amount_minor": None,
            "currency": None,
            "payee": None,
            "hold_id": None,
            "actor_id": actor_id,
            "warning": STOP_LOG_WARNING,
            "tenant_id": config.tenant_id,
            "channel": "stop_fallback",
            "log_problems": list(log_problems),
        }
        if detail is not None:
            fields["detail"] = detail
        return append_record(stop_fallback_path(self.state_dir), fields)

    def _read_state_for_ops(self) -> dict[str, Any]:
        try:
            return self._read_state()
        except (LogError, OSError, json.JSONDecodeError, ValueError):
            recovered = _empty_state()
            recovered["outage_pending"] = True
            return recovered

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
