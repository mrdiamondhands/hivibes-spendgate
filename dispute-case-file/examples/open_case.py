"""Open a local case file. Not legal advice. Not arbitration. Makes no rulings."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dispute_case_file.casefile import DISCLAIMER, CaseFile


def main() -> int:
    case = CaseFile(Path(".dcf-example"))
    opened = case.open_case(
        complainant_role="client",
        respondent_role="operator",
        dispute="the agent paid the wrong vendor",
    )
    print(json.dumps({"case_id": opened["case_id"], "disclaimer": DISCLAIMER}, indent=2))
    print(DISCLAIMER)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
