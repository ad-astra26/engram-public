"""WORK THAT HAS NOT LANDED — the one fact at session open that nothing else knows."""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

#: A session open may not wait on git. Local reads are milliseconds; this only bounds a pathological
#: repo (a filesystem stall, an index lock held by another process).
_TIMEOUT_S = 3.0

#: How many stranded branches to name before summarising. The line must stay one glance.
_MAX_BRANCHES = 3


def _git(root: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def _age(iso: str) -> str:
    """*"6 days"* — the half that makes a row actionable. `""` when the stamp cannot be read."""
    try:
        when = datetime.fromtimestamp(int(iso), tz=timezone.utc)
    except (TypeError, ValueError):
        return ""
    seconds = max(0, int((datetime.now(timezone.utc) - when).total_seconds()))
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return "just now"


def state(root: Path) -> dict:
    """`{unpushed, branches}` — the raw facts, so a caller can render or assert on them."""
    root = Path(root)
    if not _git(root, "rev-parse", "--git-dir"):
        return {"unpushed": 0, "branches": []}

    unpushed = 0
    if _git(root, "rev-parse", "--verify", "-q", "origin/main"):
        unpushed = int(_git(root, "rev-list", "--count", "origin/main..main") or 0)

    branches = []
    listing = _git(root, "for-each-ref", "--format=%(refname:short)\t%(committerdate:unix)",
                   "refs/heads/")
    for line in listing.splitlines():
        name, _, stamp = line.partition("\t")
        if not name or name == "main":
            continue
        n = int(_git(root, "rev-list", "--count", f"main..{name}") or 0)
        if n:
            branches.append((name, n, _age(stamp)))
    branches.sort(key=lambda b: -b[1])
    return {"unpushed": unpushed, "branches": branches}


def summary(root: Path) -> str:
    """One line, or `""` when everything has landed. Silence when clean is the design."""
    st = state(root)
    parts = []
    if st["unpushed"]:
        parts.append(f"{st['unpushed']} commit(s) unpushed on `main`")
    for name, n, age in st["branches"][:_MAX_BRANCHES]:
        parts.append(f"`{name}` +{n} not on main" + (f" ({age})" if age else ""))
    extra = len(st["branches"]) - _MAX_BRANCHES
    if extra > 0:
        parts.append(f"+{extra} more branch(es)")
    if not parts:
        return ""
    return "⚠️ **NOT LANDED** — " + " · ".join(parts)
