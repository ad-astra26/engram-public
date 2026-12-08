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
