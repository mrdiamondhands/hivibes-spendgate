"""Harmless harness example. No payments and no network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from spendgate.config import example_config
from spendgate.engine import SpendGate
from spendgate.harness import SafetyHarness, ToolCall


def main() -> int:
    workspace = Path(".spendgate-example")
    workspace.mkdir(parents=True, exist_ok=True)
    config_path = workspace / "spendgate.json"
    config_path.write_text(json.dumps(example_config(), indent=2) + "\n", encoding="utf-8")
    gate = SpendGate(config_path, workspace / "state")
    gate.initialize()
    harness = SafetyHarness(gate)
    harness.register("echo", lambda text="": text)
    result = harness.invoke(ToolCall("buyer", "echo", {"text": "hello"}, session_id="example"))
    print(json.dumps({"ran": result.ran, "output": result.output}, indent=2))
    return 0 if result.ran else 1


if __name__ == "__main__":
    raise SystemExit(main())
