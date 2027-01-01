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
from spendgate.engine import SpendGate


def run_example(workspace: Path) -> dict[str, object]:
    workspace.mkdir(parents=True, exist_ok=True)
    config_path = workspace / "spendgate.json"
    config_path.write_text(json.dumps(example_config(), indent=2) + "\n", encoding="utf-8")
    gate = SpendGate(config_path, workspace / "gate-state")
    gate.initialize()
    log = ActionRefusalLog(workspace / "actions.jsonl")
    mirror = SpendgateMirror(log)

    allowed = gate.check("buyer", "pay-invoice", 500, "USD", "office-supplies")
    mirror.mirror(allowed, plan=["check cap", "pay office-supplies"])
    held = gate.check("buyer", "pay-invoice", 500, "USD", "new-vendor")
    mirror.mirror(held, plan=["check payee", "hold for human"])
    approved = gate.approve(held.hold_id, "owner")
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
