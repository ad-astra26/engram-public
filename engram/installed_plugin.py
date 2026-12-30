"""Which engram plugin Claude Code has INSTALLED — read from the host's own record, never from the
cache.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

#: The host's registry file, relative to its config directory (`~/.claude`).
REGISTRY = Path("plugins") / "installed_plugins.json"


class Install(NamedTuple):
    name: str
    market: str
    version: str
    install_path: Path


def registry_path(claude_dir: Path) -> Path:
    return Path(claude_dir) / REGISTRY


def engram_installs(claude_dir: Path) -> list[Install]:
    """Every INSTALLED engram plugin entry, in registry order. `[]` when the host has no registry at all."""
    path = registry_path(claude_dir)
    if not path.exists():
        return []
    plugins = json.loads(path.read_text(encoding="utf-8")).get("plugins") or {}
    out: list[Install] = []
    for key, entries in plugins.items():
        name, _, market = key.partition("@")
        if "engram" not in name:
            continue
        for entry in entries or []:
            out.append(Install(name, market, str(entry.get("version", "?")), Path(entry.get("installPath", ""))))
    return out
