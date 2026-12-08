"""THE RECALL HOME — one row per `ask`, kept where it is read and never rotated away (mechanic.)."""
from __future__ import annotations

import contextlib
import json
from datetime import datetime
from pathlib import Path

#: The file, under the store root. `Store._INDEX_INPUT_FILES` and the sync `_NEVER` list name it too; the
#: proof `tests/test_a_recall_survives_rotation.py` holds them to this one spelling.
FILE = "recall.jsonl"

#: The `event` every row carries — the same row `telemetry.record` wrote, so a backfilled row and a new one are
#: indistinguishable (the row's fields do not change).
EVENT = "recall"

LOCK_WAIT_S = 5.0


def path(store) -> Path:
    return Path(store.root) / FILE


def _lock_path(store) -> Path:
    # A SIBLING lockfile, not a lock on the file itself (the `chain._exclusive` shape): `backfill` CREATES the
    # home by an atomic rename, and a lock taken on the data file's inode would not survive that rename.
    return Path(store.root) / (FILE + ".lock")


@contextlib.contextmanager
def _locked(store, wait_s: float = LOCK_WAIT_S):
    """The home's exclusive lock, within `wait_s` or `TimeoutError` — `chain`'s own primitives, never a
    second lock discipline.
    """
    from engram.chain import _unlock, _wait_for_lock
    lock = _lock_path(store)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as lf:              # a+ (never truncate) so the msvcrt byte-lock survives
        if not _wait_for_lock(lf, wait_s):
            raise TimeoutError(f"the recall lock was held longer than {wait_s}s")
        try:
            yield
        finally:
            _unlock(lf)


def _gather(store) -> list[dict]:
    """Every `recall` row in every telemetry file — rotated and current — once each, in `ts` order. Reads
    only.
    """
    from engram import telemetry
    # `having`: every recall row's JSON holds `"recall"`, so the ~99.8% of lines that do not are never parsed
    return [r for r in telemetry.read_history(store, having=(f'"{EVENT}"',)) if r.get("event") == EVENT]


def _backfill_locked(store) -> int:
    """`backfill`'s body, for a caller that already holds the lock. The absence check is HERE, under the
    lock, so two first callers cannot both write the history, and no append can land before it.
    """
    p = path(store)
    if p.exists():
        return 0
    from engram.store import atomic_write
    found = _gather(store)
    atomic_write(p, "".join(json.dumps(r) + "\n" for r in found))   # one write: the old state or the whole home
    return len(found)


def backfill(store) -> int:
    """Create the home from the telemetry history, once. Returns the rows written; `0` when it exists."""
    if path(store).exists():
        return 0
    with _locked(store):
        return _backfill_locked(store)


def record(store, row: dict) -> None:
    """Append one recall row. Never raises into the `ask` that made it; a lost row is logged as an ERROR,
    because unlike a metric it is evidence the keys index learns from
    (`logs.swallowed(advisory=False)`).
    """
    try:
        line = {"ts": datetime.now().isoformat(), "event": EVENT, **row}
        with _locked(store):
            _backfill_locked(store)                    # the history first, so this row lands after it
            with path(store).open("a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
                f.flush()
        # ⛔ NEVER ROTATED — no `_rotate_if_needed` here, on purpose. See the module docstring.
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("recalls", "record", exc, advisory=False)


def read(store) -> list[dict]:
    """The rows, WITHOUT writing anything: the home when it exists, else the history it will be backfilled
    from. For a reader that must stay read-only — a measurement over a store it does not own.
    """
    from engram import telemetry
    p = path(store)
    return telemetry.read_jsonl(p) if p.exists() else _gather(store)


def rows(store) -> list[dict]:
    """Every recall row ever recorded, oldest first — the one reader every consumer uses."""
    if not path(store).exists():
        try:
            backfill(store)
        except (TimeoutError, OSError) as exc:
            from engram import logs as _logs
            _logs.get("recalls").warning(
                "could not backfill %s (%s: %s) — reading the telemetry history directly this time",
                FILE, type(exc).__name__, exc)
    return read(store)
