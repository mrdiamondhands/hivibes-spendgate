"""Mirror spendgate decisions into the action and refusal log.

This example does not move money.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(REPO / "src"))

from action_refusal_log.adapter import SpendgateMirror
from action_refusal_log.log import ActionRefusalLog
from action_refusal_log.verify import verify_log
from spendgate.config import example_config
from spendgate.identity import hash_token, new_token
from spendgate.engine import SpendGate


def run_example(workspace: Path) -> dict[str, object]:
    workspace.mkdir(parents=True, exist_ok=True)
    config_path = workspace / "spendgate.json"
    # Throwaway demo tokens, generated fresh for this run and kept in memory.
    # Only their SHA-256 hashes are written to the config.
    tokens = {name: new_token() for name in ("owner", "backup", "buyer", "buyer-helper")}
    config = example_config()
    config["identity_hashes"] = {name: hash_token(token) for name, token in tokens.items()}
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    gate = SpendGate(config_path, workspace / "gate-state")
    gate.initialize()
    log = ActionRefusalLog(workspace / "actions.jsonl")
    mirror = SpendgateMirror(log)

    allowed = gate.check("buyer", "pay-invoice", 500, "USD", "office-supplies", identity_token=tokens["buyer"])
    mirror.mirror(allowed, plan=["check cap", "pay office-supplies"])
    held = gate.check("buyer", "pay-invoice", 500, "USD", "new-vendor", identity_token=tokens["buyer"])
    mirror.mirror(held, plan=["check payee", "hold for human"])
    approved = gate.approve(held.hold_id, "owner", identity_token=tokens["owner"])
    mirror.mirror({**approved.to_dict(), "actor_id": "owner"})

    return {
        "outcomes": [record["outcome"] for record in log.records()],
        "verify": verify_log(log.path) == [],
    }


def main() -> int:
    result = run_example(Path(".action-refusal-example"))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
