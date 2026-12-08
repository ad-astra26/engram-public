"""Refusing to sync a store that something ELSE is already replicating."""
from __future__ import annotations

from pathlib import Path

#: Sentinels the major sync tools leave at the ROOT of a folder they replicate. Detection is by
#: marker rather than by folder NAME wherever possible: a directory called `Dropbox` proves nothing
#: (anyone may name one that), while `.dropbox` is written by the client itself.
_MARKERS: dict[str, str] = {
    ".dropbox": "Dropbox",
    ".dropbox.cache": "Dropbox",
    ".stfolder": "Syncthing",
    ".stversions": "Syncthing",
    ".icloud": "iCloud",
    ".Mobile Documents": "iCloud",
    ".onedrive": "OneDrive",
    ".tmp.driveupload": "Google Drive",
    ".dvcs-sync": "a sync tool",
}


def nested_sync_conflict(store_root: Path) -> str | None:
    """The name of the tool already replicating this store, or `None`."""
    try:
        here = Path(store_root).resolve()
    except OSError:
        return None
    for d in [here, *here.parents]:
        for marker, tool in _MARKERS.items():
            try:
                if (d / marker).exists():
                    return (f"{tool} is already replicating {d} — and this store lives inside it. "
                            f"Two sync systems writing one append-only chain corrupt it permanently, "
                            f"and the damage reads as TAMPERING rather than as a conflict. "
                            f"Move the store outside {d}, or turn off one of the two. "
                            f"(The TRANSPORT may safely live in a synced folder; the store may not.)")
            except OSError:
                continue
    return None
