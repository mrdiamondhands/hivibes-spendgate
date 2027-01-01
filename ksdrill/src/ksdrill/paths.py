"""Locate sibling local packages in this private draft. No network lookups."""

from __future__ import annotations

import sys
from pathlib import Path

KSDRILL_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = KSDRILL_ROOT.parent


def add_local_packages() -> None:
    candidates = (
        REPO_ROOT / "src",
        REPO_ROOT / "action-refusal-log" / "src",
        KSDRILL_ROOT / "src",
    )
    for path in candidates:
        text = str(path)
        if path.is_dir() and text not in sys.path:
            sys.path.insert(0, text)
