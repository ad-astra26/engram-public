"""How much room the store's filesystem has — the ONE gauge."""
from __future__ import annotations

import errno
import shutil
from pathlib import Path


def is_out_of_space(err) -> bool:
    """Is this failure a FULL DISK — given the exception, or the `repr` of one ( a2)?"""
    if isinstance(err, OSError) and err.errno == errno.ENOSPC:
        return True
    text = err if isinstance(err, str) else repr(err)
    return "ENOSPC" in text or "No space left on device" in text or "[Errno 28]" in text


def free_bytes(path: Path) -> int:
    """Bytes free on the filesystem holding `path` (its nearest existing ancestor)."""
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def headroom(root: Path) -> dict:
    """`{free, floor, ok, mount}` for the store at `root` — the question every surface asks."""
    from engram import config as _config
    floor = int(_config.load(root).disk_floor_mb) * 2**20
    free = free_bytes(root)
    return {"free": free, "floor": floor, "ok": free >= floor, "mount": str(Path(root).resolve().anchor)}


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} TB"


def warning(root: Path) -> str:
    """The loud line, or `""` when there is nothing to say — a gauge that always speaks is wallpaper."""
    h = headroom(root)
    if h["ok"]:
        return ""
    return (f"🚨 DISK: {human(h['free'])} free on {h['mount']} — below the {human(h['floor'])} floor "
            f"(`disk_floor_mb`). Every write is failing or about to (ENOSPC); nothing below is reliable "
            f"until space is freed.")
