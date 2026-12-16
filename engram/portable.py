"""POSIX-only names, each with its Windows fallback — the ONE place a module may reach for one."""
from __future__ import annotations

import os
import signal

#: Refuse to follow a symlink when opening — on POSIX. Windows has no such flag; a planted link there needs
#: privileges an ordinary user does not have, so the open proceeds without it.
O_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)

#: The signal that cannot be ignored — on POSIX. On Windows `os.kill` with SIGTERM already terminates.
SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def fchmod(fd: int, mode: int) -> None:
    """Set an open file's mode where the OS has one (POSIX); Windows has no owner/group/other bits to set."""
    if hasattr(os, "fchmod"):
        os.fchmod(fd, mode)


def getuid() -> int | None:
    """This process's user id on POSIX; `None` on Windows, which has no numeric uid."""
    return os.getuid() if hasattr(os, "getuid") else None


def utf8_stdio() -> None:
    """Make stdout/stderr UTF-8 with replacement where they are not already UTF-8."""
    import sys
    for stream in (sys.stdout, sys.stderr):
        enc = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if enc != "utf8" and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):        # silent-ok: a stream that cannot be reconfigured keeps its encoding
                pass


#: Windows process-creation flags for a background child: no console (so no window), its own process group (a
#: Ctrl+C in the parent's console does not reach it), and out of the parent's job object where the job allows it
#: (a host that kills its job when a hook exits would otherwise kill the child with it).
_DETACHED_PROCESS, _NEW_GROUP, _BREAKAWAY = 0x00000008, 0x00000200, 0x01000000


def popen_detached(cmd, **kw):
    """Start `cmd` so it outlives the process that started it and never writes into its terminal — on every
    OS.
    """
    import subprocess
    if os.name != "nt":
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    try:
        return subprocess.Popen(cmd, creationflags=_DETACHED_PROCESS | _NEW_GROUP | _BREAKAWAY, **kw)
    except PermissionError:                     # the job forbids breakaway: still detached from the console
        return subprocess.Popen(cmd, creationflags=_DETACHED_PROCESS | _NEW_GROUP, **kw)


def replace(src, dst) -> None:
    """Rename `src` over `dst`, atomically — the ONE rename-over in engram."""
    if os.name != "nt":
        os.replace(src, dst)
        return
    import time
    delay, waited = 0.01, 0.0
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if waited >= 2.0:
                raise
            time.sleep(delay)
            waited += delay
            delay = min(delay * 2, 0.25)
