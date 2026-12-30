"""THE STAGING FILES A KILLED WRITE LEAVES BEHIND — swept on the slow tick."""
from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path

from engram import logs, procs

#: `<name>.<pid>-<8 lowercase hex>.partial` — the shape `paths.partial_path` writes.
PARTIAL_NAME = re.compile(r"^.+\.(\d+)-[0-9a-f]{8}\.partial$")

LEGACY_NAMES = (
    re.compile(r"^\.(?:fast|work|slow)\.(\d+)\.tmp$"),                     # `lanes._write_lane`
    re.compile(r"^\.device\.(\d+)\.[0-9a-f]+\.tmp$"),                      # `device` / `sync.keyring` mint
    re.compile(r"^.+\.tmp-(\d+)$"),                                         # `release` / `vault` latest link
    re.compile(r"^.+\.(\d+)\.partial$"),                                    # the old private writer in `paths`
    re.compile(r"^\..+\.tmp$()"),                                           # `endings`, `sync/*` — no pid
    re.compile(r"^[^.].*\.json\.tmp$()"),                                   # the queue's old writer — no pid
    re.compile(r"^.+\.staged$()"),                                          # `digest`'s verified rewrite — no pid
)
#: A day: beyond every lane ceiling (the slow lane's is 3 h), so a cycle still running old code after an upgrade has ended.
LEGACY_MIN_AGE_S = 86400.0


def _legacy_pid(fname: str) -> "int | None | bool":
    """The pid a legacy name carries, `None` if it carries none, `False` if it is not a legacy name at all."""
    for pat in LEGACY_NAMES:
        m = pat.match(fname)
        if m:
            return int(m.group(1)) if m.group(1) else None
    return False


def is_staging(name: str) -> bool:
    """Is `name` a staging entry — today's grammar or a legacy one? `release.prune` asks this to leave them
    to the sweep.
    """
    return PARTIAL_NAME.match(name) is not None or _legacy_pid(name) is not False


def _remove(path: Path, st) -> None:
    """A file or a link is unlinked — a link's TARGET is never touched; a staged directory is removed
    without following the links inside it.
    """
    if stat.S_ISDIR(st.st_mode):
        import shutil
        shutil.rmtree(path)
    else:
        path.unlink()


def sweep(root: Path, min_age_s: float = 3600.0, *, legacy: "list[Path] | None" = None) -> list[Path]:
    """Remove every abandoned staging entry under `root`; return the paths removed."""
    removed: list[Path] = []
    now = time.time()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept_dirs = []
        for fname in [*filenames, *dirnames]:
            m = PARTIAL_NAME.match(fname)
            if m is not None:
                pid, floor, old = int(m.group(1)), min_age_s, False
            else:
                lp = _legacy_pid(fname)
                if lp is False:
                    if fname in dirnames:
                        kept_dirs.append(fname)
                    continue
                pid, floor, old = lp, LEGACY_MIN_AGE_S, True
            path = Path(dirpath) / fname
            try:
                st = os.lstat(path)
                if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                    continue
                if now - st.st_mtime < floor or (pid is not None and procs.pid_exists(pid)):
                    if fname in dirnames:
                        kept_dirs.append(fname)          # a staging dir in flight: never walked into, never touched
                    continue
                _remove(path, st)
            except FileNotFoundError:
                continue        # silent-ok: its writer renamed it into place between listing and removal
            except OSError as exc:
                logs.swallowed("partials", f"sweeping the stale staging entry {path}", exc)
                continue
            removed.append(path)
            if old and legacy is not None:
                legacy.append(path)
        dirnames[:] = [d for d in dirnames if d in kept_dirs and not (Path(dirpath) / d).is_symlink()]
    return removed
