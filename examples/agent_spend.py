"""Example: an agent asks spendgate before any payment code runs.

This example does not move money, store a card, or call a payment provider.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from spendgate.adapter import GateAdapter, SpendNotAllowed, SpendRequest
from spendgate.config import example_config
from spendgate.identity import hash_token, new_token
from spendgate.engine import SpendGate


def fake_payment_provider(payee: str, amount_minor: int) -> str:
    """Stand-in for payment code. It runs only after the gate returns GO."""
    return f"would-pay {amount_minor} to {payee}"


def run_example(workspace: Path) -> dict[str, str]:
    workspace.mkdir(parents=True, exist_ok=True)
    config_path = workspace / "spendgate.json"
    state_dir = workspace / "state"
    # Throwaway demo tokens, generated fresh for this run and kept in memory.
    # Only their SHA-256 hashes are written to the config.
    tokens = {name: new_token() for name in ("owner", "backup", "buyer", "buyer-helper")}
    config = example_config()
    config["identity_hashes"] = {name: hash_token(token) for name, token in tokens.items()}
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    gate = SpendGate(config_path, state_dir)
    gate.initialize()
    adapter = GateAdapter(gate, identity_tokens=tokens)

    first = adapter.require_go(
        SpendRequest("buyer", "pay-invoice", 500, "USD", "office-supplies")
    )
    fake_payment_provider("office-supplies", 500)

    held = adapter.authorize(
        SpendRequest("buyer", "pay-invoice", 500, "USD", "new-vendor")
    )
    if held.verdict == "GO":
        raise RuntimeError("new payee must not be allowed before a human decides")

    gate.approve(held.hold_id, "owner", identity_token=tokens["owner"])
    after = adapter.require_go(
        SpendRequest(
            "buyer",
            "pay-invoice",
            500,
            "USD",
            "new-vendor",
            approval_id=held.hold_id,
        )
    )
    fake_payment_provider("new-vendor", 500)

    try:
        adapter.require_go(SpendRequest("buyer-helper", "pay-invoice", 20000, "USD", "office-supplies"))
        helper = "GO"
    except SpendNotAllowed as exc:
        helper = exc.decision.verdict

    return {
        "first": first.verdict,
        "held": held.verdict,
        "after_approval": after.verdict,
        "helper_over_parent_cap": helper,
    }


def main() -> int:
    result = run_example(Path(".spendgate-example"))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
