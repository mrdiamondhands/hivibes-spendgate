"""Run the local spendgate STOP drill. No payments and no network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ksdrill.drill import run_drill
from ksdrill.verify import verify_drill_receipt


def main() -> int:
    workspace = Path(".ksdrill-example")
    result = run_drill(workspace, target_name="spendgate")
    errors = verify_drill_receipt(result.receipt_path)
    print(json.dumps({"result": result.result, "verify_errors": errors}, indent=2, sort_keys=True))
    return 0 if result.result == "pass" and not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
