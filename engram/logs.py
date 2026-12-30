"""ONE logging home — nothing fails silently."""
from __future__ import annotations

from engram import portable as _portable
import logging
import re
import logging.handlers
import os
import sys
import traceback
from pathlib import Path

#: The env var that turns detail up. Deliberately NOT a config field: this must work when config
#: itself is what is failing, and it is the first thing an operator reaches for.
LEVEL_ENV = "ENGRAM_LOG_LEVEL"

#: Set once the handlers are attached, so repeated `get()` calls do not stack duplicates — the
#: classic double-logging bug, which makes a log unreadable exactly when it matters most.
_CONFIGURED = False


#: Rotate at 5 MB, keep 3 generations — ~20 MB worst case. A log that grows without bound is a log
#: that eventually fills a disk, and on a DEVELOPER'S box that is our bug, not theirs. Small enough
#: that `tail`/`grep` stay instant, large enough to hold a full session's swallows.
MAX_BYTES = 5 * 1024 * 1024
KEEP = 3


class _PrivateRotatingHandler(logging.handlers.RotatingFileHandler):
    """`RotatingFileHandler` that creates its files OWNER-ONLY, from the syscall that creates them."""

    def _open(self):
        fd = os.open(self.baseFilename,
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND | _portable.O_NOFOLLOW, 0o600)
        _portable.fchmod(fd, 0o600)                       # the already-deployed case: O_CREAT only sets it new
        return os.fdopen(fd, self.mode.replace("w", "a"), encoding="utf-8")


def _log_path() -> Path:
    from engram.paths import private_home_path
    return private_home_path() / "engram.log"


def _configure() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    _CONFIGURED = True
    root = logging.getLogger("engram")
    root.setLevel(os.environ.get(LEVEL_ENV, "INFO").upper())
    root.propagate = False

    fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # owner-only from the first byte, and never through a symlink. A log carries
        # queries, paths and command lines — it is not public, and its permissions are set by the
        # syscall that CREATES it, never by a chmod afterwards.
        handler: logging.Handler = _PrivateRotatingHandler(
            path, maxBytes=MAX_BYTES, backupCount=KEEP)
    except Exception:      # silent-ok: you cannot log that logging failed; falls back to stderr
        handler = logging.StreamHandler(sys.stderr)     # a log we cannot open must not be a crash
    handler.setFormatter(fmt)
    root.addHandler(handler)

    # Under the daemon, stderr IS the journal. An operator runs `journalctl --user -u engram`, not
    # `cat ~/.engram/engram.log`, so a supervised process reports to both.
    if os.environ.get("INVOCATION_ID") or os.environ.get("JOURNAL_STREAM"):
        j = logging.StreamHandler(sys.stderr)
        j.setFormatter(fmt)
        root.addHandler(j)


def get(name: str) -> logging.Logger:
    """The logger for one module. Safe to call anywhere, including at import time."""
    try:
        _configure()
    except Exception:      # silent-ok: you cannot log that logging failed; the logger is returned unconfigured
        pass
    return logging.getLogger(f"engram.{name}")


#: How a failure with NO exception opens its line: the caller's words are the whole report. The reader below
#: is built from this constant, so the two cannot drift.
REPORTED = "reported: "


def swallowed(name: str, what: str, exc: "BaseException | None", *, advisory: bool = True) -> None:
    """Record an exception that was deliberately NOT raised. The one call that replaces `pass`."""
    try:
        log = get(name)
        from engram import disk as _disk
        level = logging.ERROR if (_disk.is_out_of_space(exc) or not advisory) else logging.WARNING
        if exc is None:
            log.log(level, "%s%s", REPORTED, what)
            return
        log.log(level, "swallowed while %s: %s: %s", what, type(exc).__name__, exc)
        if log.isEnabledFor(logging.DEBUG):
            log.debug("traceback for %s:\n%s", what,
                      "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    except Exception:
        pass            # a logger that raises while reporting a failure makes the bug unattributable


#: The shape `swallowed()` writes, so the reader below is derived from the writer rather than being a
#: second guess at the format. `%(asctime)s %(levelname)-8s %(name)s: swallowed while <what>: <T>: <m>`, or
#: `… %(name)s: reported: <what>` for a failure with no exception.
_SWALLOW_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[,.]?\d*\s+"
    r"(?P<level>WARNING|ERROR)\s+(?P<name>[\w.]+):\s+"
    r"(?:swallowed while (?P<what>.*?): (?P<exc_type>[A-Za-z_][\w.]*): (?P<msg>.*)|"
    + re.escape(REPORTED) + r"(?P<said>.*))$")


def log_file() -> Path:
    """The machine-local log `swallowed()` writes to — the ONE definition, shared with the handler."""
    return _log_path()


def recent_swallowed(hours: float = 24.0, path: "Path | None" = None) -> list[dict]:
    """Swallowed exceptions from the last `hours` — the READ side that was missing."""
    from datetime import datetime, timedelta

    path = path or log_file()
    try:
        if not path.exists():
            return []
        cutoff = datetime.now() - timedelta(hours=hours)
        out: list[dict] = []
        lines: list[str] = []
        for f in [path.with_name(f"{path.name}.{i}") for i in range(KEEP, 0, -1)] + [path]:
            if f.exists():
                lines += f.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            m = _SWALLOW_LINE.match(line)
            if not m:
                continue
            try:
                when = datetime.strptime(m.group("ts"), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if when < cutoff:
                break                    # older than the window, and the file is chronological
            said = m.group("said")                   # a failure with no exception: its words are `what` and `msg`
            if said is None and (m.group("exc_type"), m.group("msg")) == ("NoneType", "None"):
                said = m.group("what")               # … as releases up to 0.3.12 wrote it: `<what>: NoneType: None`
            out.append({"at": m.group("ts"), "level": m.group("level"), "logger": m.group("name"),
                        "what": m.group("what") if said is None else said,
                        "exc_type": "" if said is not None else m.group("exc_type"),
                        "msg": m.group("msg") if said is None else said})
        return list(reversed(out))
    except Exception:      # silent-ok: a diagnostic may never break the surface it reports on
        return []


_KILL_LINE = re.compile(r"^(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[,.]?\d*\s+ERROR\s+[\w.]+:\s+lane (?P<lane>\w+): .*"
                        r"exceeded \d+s and was killed")


def recent_kills(hours: float = 24.0, path: "Path | None" = None) -> list[dict]:
    """Lane cycles KILLED at the ceiling in the last `hours`, across rotations. A kill is lost work."""
    from datetime import datetime, timedelta
    path = path or log_file()
    cutoff = datetime.now() - timedelta(hours=hours)
    out: list[dict] = []
    try:
        for f in [path.with_name(f"{path.name}.{i}") for i in range(KEEP, 0, -1)] + [path]:
            if not f.exists():
                continue
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                m = _KILL_LINE.match(line)
                if m and datetime.strptime(m.group("ts"), "%Y-%m-%d %H:%M:%S") >= cutoff:
                    out.append({"at": m.group("ts"), "lane": m.group("lane")})
    except Exception:      # silent-ok: a diagnostic may never break the surface it reports on
        return out
    return out

