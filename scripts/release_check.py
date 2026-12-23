#!/usr/bin/env python3
"""A release is a tag whose version, package, `engram --version` and changelog agree — or it is
refused.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    tag = (argv[1] if len(argv) > 1 else "").strip()
    problems = []
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        problems.append(f"the tag {tag!r} is not vX.Y.Z")
    version = tag.lstrip("v")
    code = re.search(r'^__version__ = "([^"]+)"$', (HERE / "engram" / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not code or code.group(1) != version:
        problems.append(f"engram/__init__.py says {code.group(1) if code else None!r}, the tag says {version!r}")
    project = tomllib.loads((HERE / "pyproject.toml").read_text(encoding="utf-8"))
    derived = project.get("tool", {}).get("setuptools", {}).get("dynamic", {}).get("version")
    if "version" in project.get("project", {}) or derived != {"attr": "engram.__version__"}:
        problems.append("pyproject.toml must DERIVE the package version from the code (`dynamic = [\"version\"]` and "
                        "`[tool.setuptools.dynamic] version = {attr = \"engram.__version__\"}`) and state none of its own")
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
