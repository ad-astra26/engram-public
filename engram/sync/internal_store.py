"""The client's INTERNAL store — per-machine state that is never surfaced and never syncs."""
from __future__ import annotations

import json
from pathlib import Path

#: Dotted (see the module docstring — this is the whole reason the module exists as one home).
INTERNAL_DIR = ".engram-internal"


def path_for(store_root: Path | str, name: str) -> Path:
    return Path(store_root) / INTERNAL_DIR / f"{name}.json"


def read(store_root: Path | str, name: str) -> dict:
    """The record, or `{}`. A first run has none, and that is normal — never an exception path."""
    try:
        doc = json.loads(path_for(store_root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def write(store_root: Path | str, name: str, doc: dict) -> Path:
    """Replace the record. Private from the creating syscall, and ATOMIC."""
    from engram.paths import write_private_atomic

    target = path_for(store_root, name)
    write_private_atomic(target, json.dumps(doc, indent=1))
    return target


def update(store_root: Path | str, name: str, mutate) -> dict:
    """Read-modify-write the record under an EXCLUSIVE LOCK. The only safe way to change one."""
    from engram.chain import _lock, _unlock
    from engram.paths import write_private_atomic

    target = path_for(store_root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    with lock_path.open("a+") as lf:
        _lock(lf)
        try:
            doc = read(store_root, name)
            returned = mutate(doc)
            doc = returned if isinstance(returned, dict) else doc
            write_private_atomic(target, json.dumps(doc, indent=1))
            return doc
        finally:
            _unlock(lf)


def clear(store_root: Path | str, name: str) -> None:
    """Forget it. Used by `engram signup --restart`, which says what it abandons before it does."""
    path_for(store_root, name).unlink(missing_ok=True)
