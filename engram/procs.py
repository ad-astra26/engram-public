"""Process ancestry — the ONLY module in Engram that reads the OS process table."""
from __future__ import annotations

import os
from pathlib import Path

MAX_ANCESTRY_HOPS = 16


def _fields_after_comm(pid: int) -> list[str] | None:
    """The whitespace-split fields of `/proc/<pid>/stat` AFTER `comm`, or `None` if unreadable."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None                      # no /proc (not Linux), or the process died mid-read
    close = raw.rfind(")")
    if close < 0:
        return None
    return raw[close + 2:].split()


def _field(pid: int, n: int) -> int | None:
    """Field `n` of `/proc/<pid>/stat` (1-indexed, as `proc(5)` numbers them) as an int."""
    fields = _fields_after_comm(pid)
    if fields is None or len(fields) <= n - 3:
        return None
    try:
        return int(fields[n - 3])
    except ValueError:
        return None


def parent_of(pid: int) -> int | None:
    """The parent pid — `/proc/<pid>/stat` field 4. `None` when it cannot be read."""
    return _field(pid, 4)


def state(pid: int) -> str | None:
    """The process STATE letter — `/proc/<pid>/stat` field 3 (`R`, `S`, `T` stopped, `Z` zombie…). `None`
    if unreadable.
    """
    fields = _fields_after_comm(pid)
    return fields[0] if fields else None


def started_at(pid: int) -> int | None:
    """The process start time in clock ticks since boot — `/proc/<pid>/stat` field 22."""
    return _field(pid, 22)


def pid_exists(pid: int) -> bool:
    """Does a process with this pid exist — ANY process, ours or not? The ONE answer."""
    if os.name == "nt":
        return True                      # cannot ask without killing it — see above
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                      # silent-ok: it exists; we simply may not signal it
    except OverflowError:
        return False                     # silent-ok: a pid beyond the C int range cannot name a live process
    return True


def owner_alive(pid: int, started: int) -> bool:
    """Is the process that owned a session still the SAME process? `(pid, started)`, never the pid alone."""
    return started_at(pid) == started


def still_running(pid: int, started: int) -> bool:
    """Is the recorded `(pid, started)` still THAT process, and not a zombie? The one answer for a record
    we wrote.
    """
    return owner_alive(pid, started) and state(pid) != "Z"


def ancestry(pid: int | None = None) -> list[tuple[int, int]]:
    """`(pid, started_at)` for this process and each ancestor, **NEAREST FIRST**."""
    out: list[tuple[int, int]] = []
    current = os.getpid() if pid is None else pid
    for _ in range(MAX_ANCESTRY_HOPS):
        if current <= 1:
            break
        started = started_at(current)
        if started is not None:
            out.append((current, started))
        parent = parent_of(current)
        if parent is None:
            break
        current = parent
    return out
