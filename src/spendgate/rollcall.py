"""Fleet roll call: compare the expected register with agents actually seen."""

from __future__ import annotations

from typing import Any

MIN_INTERVAL_MINUTES = 15
MAX_INTERVAL_MINUTES = 60


class RollcallError(ValueError):
    """Roll call cannot run with the given interval or register."""


def validate_interval_minutes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RollcallError("rollcall interval must be an integer number of minutes")
    if value < MIN_INTERVAL_MINUTES or value > MAX_INTERVAL_MINUTES:
        raise RollcallError(
            f"rollcall interval must be between {MIN_INTERVAL_MINUTES} and {MAX_INTERVAL_MINUTES} minutes"
        )
    return value


def compare_fleet(
    *,
    expected: list[str] | tuple[str, ...],
    seen: dict[str, Any],
    held: dict[str, Any] | list[str] | tuple[str, ...],
    stopped: dict[str, Any] | list[str] | tuple[str, ...],
    paused: dict[str, Any] | list[str] | tuple[str, ...],
) -> dict[str, Any]:
    expected_ids = tuple(sorted(set(expected)))
    seen_ids = tuple(sorted(seen))
    held_ids = set(held)
    stopped_ids = set(stopped)
    paused_ids = set(paused)
    unregistered = tuple(agent_id for agent_id in seen_ids if agent_id not in expected_ids)
    missing = tuple(agent_id for agent_id in expected_ids if agent_id not in seen)
    held_active = tuple(agent_id for agent_id in seen_ids if agent_id in held_ids)
    stopped_active = tuple(agent_id for agent_id in seen_ids if agent_id in stopped_ids)
    paused_active = tuple(agent_id for agent_id in seen_ids if agent_id in paused_ids)
    to_pause = tuple(sorted(set(unregistered) | set(held_active) | set(stopped_active) | set(paused_active)))
    return {
        "expected": list(expected_ids),
        "seen": list(seen_ids),
        "missing": list(missing),
        "unregistered": list(unregistered),
        "held_active": list(held_active),
        "stopped_active": list(stopped_active),
        "paused_active": list(paused_active),
        "to_pause": list(to_pause),
        "expected_count": len(expected_ids),
        "seen_count": len(seen_ids),
    }
