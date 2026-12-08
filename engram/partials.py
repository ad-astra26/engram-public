"""THE STAGING FILES A KILLED WRITE LEAVES BEHIND — swept on the slow tick."""
from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path

from engram import logs, procs

#: `<name>.<pid>-<8 lowercase hex>.partial` — the shape `store.partial_path` writes.
PARTIAL_NAME = re.compile(r"^.+\.(\d+)-[0-9a-f]{8}\.partial$")


def sweep(root: Path, min_age_s: float = 3600.0) -> list[Path]:
    """Remove every abandoned staging file under `root`; return the paths removed."""
    removed: list[Path] = []
    now = time.time()
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for fname in filenames:
            m = PARTIAL_NAME.match(fname)
            if m is None:
                continue
            path = Path(dirpath) / fname
            try:
                st = os.lstat(path)
                if not stat.S_ISREG(st.st_mode):
                    continue
                if now - st.st_mtime < min_age_s:
                    continue
                if procs.pid_exists(int(m.group(1))):
                    continue
                path.unlink()
            except FileNotFoundError:
                continue        # silent-ok: its writer renamed it into place between listing and removal
            except OSError as exc:
                logs.swallowed("partials", f"sweeping the stale partial {path}", exc)
                continue
            removed.append(path)
    return removed
