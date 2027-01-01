"""Harmless harness example. No payments and no network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from spendgate.config import example_config
from spendgate.identity import hash_token, new_token
from spendgate.engine import SpendGate
from spendgate.harness import SafetyHarness, ToolCall


def main() -> int:
    workspace = Path(".spendgate-example")
    workspace.mkdir(parents=True, exist_ok=True)
    config_path = workspace / "spendgate.json"
    # Throwaway demo tokens, generated fresh for this run and kept in memory.
    # Only their SHA-256 hashes are written to the config.
    tokens = {name: new_token() for name in ("owner", "backup", "buyer", "buyer-helper")}
    config = example_config()
    config["identity_hashes"] = {name: hash_token(token) for name, token in tokens.items()}
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    gate = SpendGate(config_path, workspace / "state")
    gate.initialize()
    harness = SafetyHarness(gate)
    harness.register("echo", lambda text="": text)
    result = harness.invoke(ToolCall("buyer", "echo", {"text": "hello"}, identity_token=tokens["buyer"], session_id="example"))
    print(json.dumps({"ran": result.ran, "output": result.output}, indent=2))
    return 0 if result.ran else 1


if __name__ == "__main__":
    raise SystemExit(main())
