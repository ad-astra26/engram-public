"""The BASH GATE — refuse a command that would silently destroy uncommitted work."""
from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from engram.commands import simple_commands

_RESTORE = re.compile(r"^git\s+(checkout|restore)\b")
_BRANCH_FLAGS = ("-b", "-B", "--orphan", "--track", "--detach")


@dataclass(frozen=True)
class Verdict:
    """`blocked` plus the reason a human (or a model) can act on. Never a bare boolean."""

    blocked: bool
    reason: str = ""


def _dirty(cwd: Path, paths: list[str]) -> list[str]:
    """Which of `paths` hold uncommitted changes. when it cannot tell — the fail-open answer."""
    try:
        out = subprocess.run(["git", "-C", str(cwd), "status", "--porcelain", "--", *paths],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []                       # git missing or hung ⇒ cannot tell ⇒ allow
    if out.returncode != 0:
        return []                       # not a repo ⇒ cannot tell ⇒ allow
    hits = []
    for line in (out.stdout or "").splitlines():
        name = line[3:].strip().strip('"')
        if name:
            hits.append(name)
    return hits


def decide(payload: dict) -> Verdict:
    """Should this Bash command be refused? The ONE entry point; the CLI and the hook both use it."""
    if (payload.get("tool_name") or "") != "Bash":
        return Verdict(False)
    command = ((payload.get("tool_input") or {}).get("command") or "").strip()
    cwd = Path(payload.get("cwd") or ".")
    for _op, part in simple_commands(command):     # the ONE splitter: quotes and `$(…)` stay whole
        if part.startswith("cd "):
            try:
                _target = shlex.split(part)[1]
            except (ValueError, IndexError):
                continue                    # unparseable ⇒ leave the directory as it was
            cwd = (cwd / _target) if not _target.startswith("/") else Path(_target)
            continue
        if not _RESTORE.match(part):
            continue
        try:
            args = shlex.split(part)[2:]
        except ValueError:
            continue                    # unbalanced quotes ⇒ cannot tell ⇒ allow
        if any(a in _BRANCH_FLAGS for a in args):
            continue
        candidates = [a for a in args if not a.startswith("-") and (cwd / a).exists()]
        if not candidates:
            continue
        dirty = _dirty(cwd, candidates)
        if dirty:
            return Verdict(True,
                           f"`{part}` would DESTROY uncommitted changes in: {', '.join(dirty)}.\n"
                           f"    This is the trap recorded in `using-git-checkout-file-or-git-restore-file`, "
                           f"walked into four times.\n"
                           f"    Do this instead — copy aside BEFORE the change, restore from the copy:\n"
                           f"        cp {dirty[0]} /tmp/f.ok     # before\n"
                           f"        cp /tmp/f.ok {dirty[0]}     # to restore\n"
                           f"    Or commit first: a committed baseline makes `git checkout` safe again.")
    return Verdict(False)
