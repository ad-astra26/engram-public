"""Reap MCP servers whose host is gone — and NOTHING else (rung 3)."""
from __future__ import annotations

import os
import signal
import subprocess
from typing import Callable, Iterable

from engram import procs

#: A process is one of ours only if its command line runs the engram CLI's `mcp` subcommand. Matching
#: anything looser (the word "engram", or the module path) turns this into a process killer wearing
#: our name — `vim engram/mcp_server.py` must never look like a server.
_MARKERS = ("engram.cli", " mcp")

ProcessRow = tuple[int, int, str]


def _default_processes() -> list[ProcessRow]:
    """(pid, ppid, cmdline) for every process, via `ps`. Returns rather than raising: a diagnostic that can
    take the caller down is worse than one that reports nothing.
    """
    try:
        out = subprocess.run(["ps", "-eo", "pid=,ppid=,args="], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows: list[ProcessRow] = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows.append((int(parts[0]), int(parts[1]), parts[2]))
    return rows


def _default_kill(pid: int) -> None:
    os.kill(pid, signal.SIGTERM)


def _is_engram_mcp(cmdline: str) -> bool:
    return all(m in cmdline for m in _MARKERS)


def orphaned(
    list_processes: Callable[[], Iterable[ProcessRow]] = _default_processes,
    is_alive: Callable[[int], bool] = procs.pid_exists,
) -> list[int]:
    """PIDs of engram MCP servers whose host is gone."""
    found: list[int] = []
    for pid, ppid, cmdline in list_processes():
        if not _is_engram_mcp(cmdline):
            continue
        if ppid == 1 or not is_alive(ppid):
            found.append(pid)
    return found


def reap(
    list_processes: Callable[[], Iterable[ProcessRow]] = _default_processes,
    is_alive: Callable[[int], bool] = procs.pid_exists,
    kill: Callable[[int], None] = _default_kill,
    dry_run: bool = False,
) -> list[int]:
    """Terminate orphaned MCP servers; return the pids actually reaped (or, on a dry run, the ones that
    would be).
    """
    targets = orphaned(list_processes, is_alive)
    if dry_run:
        return targets
    reaped: list[int] = []
    for pid in targets:
        try:
            kill(pid)
        except (ProcessLookupError, PermissionError, OSError):
            continue         # already gone, or not ours to signal
        reaped.append(pid)
    return reaped
