#!/usr/bin/env python3
"""A release is a tag whose version, package, `engram --version` and changelog agree — or it is
refused.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    tag = (argv[1] if len(argv) > 1 else "").strip()
    problems = []
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        problems.append(f"the tag {tag!r} is not vX.Y.Z")
    version = tag.lstrip("v")
    pkg = re.search(r'^version\s*=\s*"([^"]+)"', (HERE / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    if not pkg or pkg.group(1) != version:
        problems.append(f"pyproject.toml says {pkg.group(1) if pkg else None!r}, the tag says {version!r}")
    if not re.search(rf"^## +v?{re.escape(version)}\b", (HERE / "CHANGELOG.md").read_text(encoding="utf-8"), re.M):
        problems.append(f"CHANGELOG.md has no `## {version}` entry")
    got = subprocess.run(["engram", "--version"], capture_output=True, text=True)
    if version not in (got.stdout + got.stderr):
        problems.append(f"`engram --version` says {(got.stdout + got.stderr).strip()!r}, not {version}")
    for p in problems:
        print(f"REFUSED: {p}")
    print(f"release {tag}: {'refused' if problems else 'version, package, engram --version and changelog agree'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
