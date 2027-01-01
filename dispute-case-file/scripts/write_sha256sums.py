#!/usr/bin/env python3
"""Write SHA256SUMS for the dispute-case-file v0.1 release artifacts."""

from __future__ import annotations

import hashlib
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
ARCHIVE = DIST / "dispute-case-file-0.1.0.tar.gz"
SUMS = ROOT / "SHA256SUMS"

INCLUDE_DIRS = ["src", "examples", "schemas", "scripts", "tests"]
INCLUDE_FILES = ["LICENSE", "NOTICE", "README.md", "pyproject.toml"]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_release_files() -> list[Path]:
    files = [ROOT / name for name in INCLUDE_FILES]
    for dirname in INCLUDE_DIRS:
        directory = ROOT / dirname
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                files.append(path)
    return files


def main() -> None:
    DIST.mkdir(parents=True, exist_ok=True)
    if ARCHIVE.exists():
        ARCHIVE.unlink()
    with tarfile.open(ARCHIVE, "w:gz") as tar:
        for path in iter_release_files():
            tar.add(path, arcname=str(Path("dispute-case-file-0.1.0") / path.relative_to(ROOT)))
    lines = [f"{sha256_file(path)}  {path.relative_to(ROOT).as_posix()}" for path in iter_release_files()]
    lines.append(f"{sha256_file(ARCHIVE)}  dist/dispute-case-file-0.1.0.tar.gz")
    SUMS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {SUMS} ({len(lines)} entries)")


if __name__ == "__main__":
    main()
