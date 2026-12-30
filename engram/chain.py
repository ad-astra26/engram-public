"""The local hash-linked event log — the first continuity chain."""
from __future__ import annotations

from engram import portable as _portable_rename

import contextlib
import contextvars
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

try:
    import fcntl


    def _lock(lf):
        fcntl.flock(lf, fcntl.LOCK_EX)

    def _unlock(lf):
        fcntl.flock(lf, fcntl.LOCK_UN)

    def _try_lock(lf) -> bool:
        """Take the lock or say NO — never wait. `True` if this process now holds it."""
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
except ImportError:  # Windows has no fcntl
    import msvcrt

    def _lock(lf):
        lf.seek(0, 2)                       # msvcrt locks a byte RANGE — ensure a byte exists at 0
        if lf.tell() == 0:
            lf.write("\0"); lf.flush()
        lf.seek(0)
        while True:
            try:
                msvcrt.locking(lf.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:
                continue                    # LK_LOCK retries ~10s then raises; loop until acquired

    def _unlock(lf):
        lf.seek(0)
        try:
            msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

    def _try_lock(lf) -> bool:
        """Take the lock or say NO — never wait. `True` if this process now holds it."""
        lf.seek(0, 2)                       # msvcrt locks a byte RANGE — ensure a byte exists at 0
        if lf.tell() == 0:
            lf.write("\0"); lf.flush()
        lf.seek(0)
        try:
            msvcrt.locking(lf.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False


#: How often to retry while waiting for the append lock. Short enough that a freed lock is taken
#: promptly, long enough that the wait is not a spin.
_RETRY_S = 0.005


class ChainBusy(RuntimeError):
    """The append lock was held longer than the caller's budget, so NOTHING was written."""


def _wait_for_lock(handle, budget_s: float) -> bool:
    """Take the append lock within `budget_s`, or answer `False` — never wait beyond it."""
    import time as _time
    deadline = _time.monotonic() + max(0.0, budget_s)
    while True:
        if _try_lock(handle):
            return True
        if _time.monotonic() >= deadline:
            return False
        _time.sleep(_RETRY_S)


class ReadOnlyChain(RuntimeError):
    """Raised when an append is attempted in a read-only process."""


_READONLY_DEPTH: "contextvars.ContextVar[int]" = contextvars.ContextVar(
    "engram_readonly_depth", default=0)


def _readonly() -> bool:
    return _READONLY_DEPTH.get() > 0 or os.environ.get("ENGRAM_READONLY", "") not in ("", "0")


@contextlib.contextmanager
def readonly():
    """Within this block, any `Chain.append` raises `ReadOnlyChain`."""
    token = _READONLY_DEPTH.set(_READONLY_DEPTH.get() + 1)
    try:
        yield
    finally:
        # ⚖️ RESET BY TOKEN, not by decrementing: the token restores exactly the value this block
        # replaced, so an unbalanced nesting cannot drift the count, and the reset is scoped to the
        # context that raised it.
        _READONLY_DEPTH.reset(token)


GENESIS = "0" * 64


def content_hash(text: str) -> str:
    """The seal-able identity of a page's knowledge (its body — frontmatter excluded)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event_hash(seq: int, kind: str, page: str, content: str, ts: str, prev: str,
                hlc: str | None = None) -> str:
    """The sealed identity of one event."""
    parts = [str(seq), kind, page, content, ts, prev]
    if hlc is not None:
        parts.append(hlc)
    return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str          # "verify" — the page's content was attested at ts
    page: str
    content_hash: str
    ts: str
    prev_hash: str
    this_hash: str
    #: The Hybrid Logical Clock key. `None` on events sealed before events carried one — they are read, kept
    #: and verified exactly as written, and sort ahead of every clocked event (see `_sort_key`).
    hlc: str | None = None


def _text_from(path: Path, start: int = 0) -> str:
    """The text of a chain file from byte `start` to its end — the ONE place `Chain._read` takes the file's
    content, so what a read cost is countable. `start` is the first byte of a line (a fold's recorded
    position).
    """
    if not start:
        return path.read_text()
    with path.open("rb") as fh:
        fh.seek(start)
        return fh.read().decode()


def _event_of_line(raw: bytes) -> "Event | None":
    """One COMPLETE chain line → its `Event`; `None` when it is not a record — skipped exactly as `_read`
    skips it. The ONE parse `Chain.fold` makes per line, so its cost is countable.
    """
    try:
        return Event(**json.loads(raw))
    except (ValueError, TypeError):
        return None


def _records(path: Path):
    """Every non-blank line of a chain file, in order, as `(line number, raw bytes, Event or None)` — ONE
    pass that keeps nothing. `None` marks a line that is not a record, by the same parse `Chain.fold`
    makes. A file that cannot be opened has no lines.
    """
    try:
        fh = path.open("rb")
    except OSError:
        return                                        # silent-ok: an absent file is an empty chain, as `_read` has it
    with fh:
        for lineno, raw in enumerate(fh, 1):
            if raw.strip():
                yield lineno, raw, _event_of_line(raw)


def _line_ending_at(fh, offset: int) -> bytes:
    """The bytes of the line that ENDS at `offset` (its own newline included) — `b""` at the start of the
    file.
    """
    pos, buf = offset, b""
    while pos > 0:
        n = min(8192, pos)
        pos -= n
        fh.seek(pos)
        buf = fh.read(n) + buf
        i = buf.rfind(b"\n", 0, len(buf) - 1)
        if i >= 0:
            return buf[i + 1:]
    return buf


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class ChainLayoutError(RuntimeError):
    """Two chains claim to be the same log. Deliberately fatal — see `_migrate_locked`."""


class Chain:
    """An append-only hash-linked log — **ONE LINE PER DEVICE**."""

    def __init__(self, path: Path):
        self.path = Path(path)  # the LOGICAL chain; bytes live under `_device_dir()`

    # ── layout ───────────────────────────────────────────────────────────────────────────────────
    def _device_dir(self) -> Path:
        """`store/log.jsonl` → `store/log/`; `chains/advise.jsonl` → `chains/advise/`."""
        return self.path.with_suffix("")

    def _mine(self) -> Path:
        """This machine's file. Imported lazily: `device` reads the machine home, and `chain` is imported on
        paths (a bare `--help`) that must not touch `~/.engram` at all.
        """
        from engram.device import device_id
        return self._device_dir() / f"{device_id()}.jsonl"

    def _device_files(self) -> list[Path]:
        """Every device's chain, in a stable order identical on every machine — **the one place the layout is
        known.** The legacy path is included when present so a not-yet-migrated store still reads.
        """
        d = self._device_dir()
        files = sorted(d.glob("*.jsonl")) if d.is_dir() else []
        if self.path.exists():
            files.insert(0, self.path)
        return files

    def device_heads(self) -> dict[str, str]:
        """`{device_id: head_hash}` — one entry per device that has written to this log."""
        out: dict[str, str] = {}
        for f in self._device_files():
            ev = self._tail_event(f)
            if ev is not None:
                out[f.stem] = ev.this_hash
        return out

    def exists(self) -> bool:
        """Has ANY device written to this log? Never `path.exists()` — that is now a layout detail."""
        return bool(self._device_files())

    _CACHE: dict[Path, tuple[tuple[int, int], list[Event]]] = {}
    #: Torn lines per chain file, refreshed by every `_read` — keyed like `_CACHE`.
    _TORN: dict = {}
    _CACHE_MAX = 32
    #: filtered reads (`events(contains=…)`), keyed `(path, text)` and validated by the same `(size, mtime)`.
    _FCACHE: dict[tuple[Path, str, int], tuple[tuple[int, int], list[Event]]] = {}

    @classmethod
    def _forget_cached_reads(cls) -> None:
        """Drop EVERY in-process read cache — what a fresh process sees. ONE door, because a second cache layer
        (`_FCACHE`) silently disarms every proof that cleared only the first.
        """
        cls._CACHE.clear()
        cls._FCACHE.clear()

    @staticmethod
    def _read(path: Path, contains: str | None = None, start: int = 0) -> list[Event]:
        try:
            st = path.stat()
        except OSError:
            Chain._CACHE.pop(path, None)
            return []
        rev = (st.st_size, st.st_mtime_ns)
        hit = Chain._CACHE.get(path)
        if hit is not None and hit[0] == rev:
            return hit[1]                    # a superset of any `contains` filter
        if contains is not None:
            fhit = Chain._FCACHE.get((path, contains, start))
            if fhit is not None and fhit[0] == rev:
                return fhit[1]               # the same filtered read of an unchanged file
        else:
            start = 0
        events: list[Event] = []
        torn: list[tuple[Path, int, str]] = []
        for lineno, ln in enumerate(_text_from(path, start).splitlines(), 1):
            if not ln.strip():
                continue
            if contains is not None and contains not in ln:
                continue                     # this line cannot be one the caller asked for
            try:
                events.append(Event(**json.loads(ln)))
            except (ValueError, TypeError):
                torn.append((path, lineno, ln[:80]))
        if contains is not None:
            # A FILTERED read is never the chain: kept apart from `_CACHE`, and its torn lines are not recorded.
            if len(Chain._FCACHE) >= Chain._CACHE_MAX:
                Chain._FCACHE.clear()
            Chain._FCACHE[(path, contains, start)] = (rev, events)   # keyed on where the read began
            return events
        Chain._TORN[path] = torn
        if len(Chain._CACHE) >= Chain._CACHE_MAX:
            Chain._CACHE.clear()
        Chain._CACHE[path] = (rev, events)
        return events

    def _migrate_locked(self) -> Path:
        """Move a legacy single-file chain into this device's slot. Caller MUST hold `_exclusive`."""
        mine = self._mine()
        mine.parent.mkdir(parents=True, exist_ok=True)   # a fresh store has no legacy file to move
        if not self.path.exists():
            return mine
        if mine.exists():
            raise ChainLayoutError(
                f"two chains for one log — legacy {self.path} and per-device {mine} both exist. "
                f"Refusing to merge or discard either: the log is append-only, so a wrong guess here "
                f"cannot be undone. Inspect both and move one aside by hand.")
        mine.parent.mkdir(parents=True, exist_ok=True)
        _portable_rename.replace(self.path, mine)   # move-ok: the legacy chain file BECOMES the per-device one
        return mine

    @staticmethod
    def _sort_key(ev: Event, dev: str) -> tuple:
        """The TOTAL order, and it must be computable identically on every machine."""
        return (ev.hlc is not None, ev.hlc or "", dev, ev.seq)

    def events(self, contains: str | None = None, start: int | None = None) -> list[Event]:
        """Every device's events in ONE order, identical on every machine."""
        files = self._device_files()

        def read(f):                         # the unfiltered call keeps its one-argument shape
            return self._read(f) if contains is None else self._read(f, contains)
        if len(files) == 1:
            if contains is not None and start:
                return self._read(files[0], contains, start)
            return read(files[0])
        rows = [(self._sort_key(ev, f.stem), ev)
                for f in files for ev in read(f)]
        rows.sort(key=lambda r: r[0])
        return [ev for _, ev in rows]

    # ── A FOLD RESUMES FROM WHERE IT STOPPED ───────────────────────────────────────────
    def _store_root(self) -> Path:
        """The store this chain belongs to. ⚠️ THE TWO LAYOUTS: a sidechain is `<root>/chains/<name>.jsonl`, so
        the root is `parent.parent`; the LOG is `<root>/log.jsonl`, where `parent.parent` would be the wrong
        directory.
        """
        return self.path.parent.parent if self.path.parent.name == "chains" else self.path.parent

    def fold_checkpoint(self, name: str) -> Path:
        """Where a fold of this chain keeps its checkpoint: `<store>/.folds/<name>.json`."""
        return self._store_root() / ".folds" / f"{name}.json"

    def fold(self, checkpoint: Path, version: str, init, step, positions: bool = False):
        """`step(state, event)` over every event, from `init()` — resumed from `checkpoint` when that is
        provably safe.
        """
        files = self._device_files()
        if len(files) != 1:
            state = init()
            for ev in self.events():                # multi-device: the merged total order, never resumed
                state = step(state, ev, None) if positions else step(state, ev)
            return state
        f = files[0]
        ck = None
        try:
            ck = json.loads(Path(checkpoint).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ck = None                               # silent-ok: no checkpoint (or an unreadable one) ⇒ the full fold
        if not isinstance(ck, dict):
            ck = None
        try:
            fh = f.open("rb")
        except OSError:
            return init()                           # the one device file vanished since the listing: nothing to fold
        with fh:
            st = os.fstat(fh.fileno())
            offset = ck.get("offset") if ck else None
            resumed = (ck is not None and ck.get("version") == version and ck.get("file") == str(f)
                       and ck.get("ino") == st.st_ino and isinstance(offset, int) and 0 <= offset <= st.st_size
                       and _sha(_line_ending_at(fh, offset)) == ck.get("tail_sha"))
            if resumed:
                state, start, tail_sha = ck.get("state"), offset, ck["tail_sha"]
            else:
                state, start, tail_sha = init(), 0, _sha(b"")
            fh.seek(start)
            data = fh.read()
        end = data.rfind(b"\n") + 1                 # complete lines only — a torn tail waits for its newline
        pos = start
        for raw in data[:end].split(b"\n"):
            here, pos = pos, pos + len(raw) + 1     # where this line starts; the next one starts after its newline
            if not raw.strip():
                continue
            ev = _event_of_line(raw)
            if ev is not None:
                state = step(state, ev, here) if positions else step(state, ev)
        if end:
            tail_sha = _sha(data[data.rfind(b"\n", 0, end - 1) + 1:end])
        if (end or not resumed) and not _readonly():
            try:
                from engram.paths import atomic_write   # lazy: `store` imports `chain`
                atomic_write(Path(checkpoint), json.dumps(
                    {"version": version, "file": str(f), "ino": st.st_ino, "offset": start + end,
                     "tail_sha": tail_sha, "state": state}))
            except (OSError, TypeError, ValueError) as exc:
                from engram import logs as _logs
                _logs.swallowed("chain", f"writing the fold checkpoint {Path(checkpoint).name}", exc)
        return state

    def _observed_max(self) -> "object | None":
        """The highest clock this device has seen — its own tail and every other device's."""
        from engram import hlc as _hlc
        tails = (self._tail_event(f) for f in self._device_files())
        return _hlc.highest(ev.hlc for ev in tails if ev is not None)

    @contextlib.contextmanager
    def _exclusive(self, wait_s: float | None = None):
        """Serialize the whole read-compute-append across processes."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        with lock.open("a+") as lf:
            if wait_s is None:
                _lock(lf)                     # fcntl (Unix) / msvcrt (Windows) — cross-platform
            elif not _wait_for_lock(lf, wait_s):
                raise ChainBusy(
                    f"the append lock on {self.path.name} was held longer than {wait_s}s — nothing "
                    f"was written, and the caller may retry")
            try:
                yield
            finally:
                _unlock(lf)

    @staticmethod
    def _tail_event(path: Path) -> "Event | None":
        """The LAST event in one file, in constant time — the last line IS the head."""
        if not path.exists() or path.stat().st_size == 0:
            return None
        with path.open("rb") as f:
            f.seek(0, 2)
            end = f.tell()
            window = min(end, 8192)
            f.seek(end - window)
            tail = f.read(window).splitlines()
        for raw in reversed(tail):
            if not raw.strip():
                continue
            try:
                return Event(**json.loads(raw))
            except (ValueError, TypeError):
                # a torn tail is a write that never completed. The head is the last
                # COMPLETE record; walking back finds it, and the full read below is the honest
                # fallback if the whole window is torn or cut mid-line.
                continue
        # A line longer than the window (never produced by us, but a truncated/edited file could):
        # fall back to the honest full read rather than guess.
        evs = Chain._read(path)
        return evs[-1] if evs else None

    def _head(self) -> tuple[int, str]:
        """`(next_seq, prev_hash)` for THIS device — never another machine's."""
        ev = self._tail_event(self._mine())
        return (ev.seq + 1, ev.this_hash) if ev else (0, GENESIS)

    def append(self, kind: str, page: str, content: str, ts: str | None = None, *,
               _unless=None, wait_s: float | None = None) -> Event:
        if _readonly():
            raise ReadOnlyChain(
                f"refusing to append to {self.path} — this process is READ-ONLY "
                f"(ENGRAM_READONLY is set, or you are inside `chain.readonly()`).\n"
                f"    The chain is APPEND-ONLY: an event written by accident can never be removed. "
                f"If you meant to write, say so by not setting it.")
        ts = ts or date.today().isoformat()
        with self._exclusive(wait_s):
            mine = self._migrate_locked()     # under the lock: no reader sees a half-moved chain
            seq, prev = self._head()
            if _unless is not None and _unless(self.events()):
                return None
            from engram import hlc as _hlc
            key = _hlc.format(_hlc.advance(self._observed_max()))   # observed, not just local
            ev = Event(seq, kind, page, content, ts, prev,
                       _event_hash(seq, kind, page, content, ts, prev, key), key)
            _needs_nl = False
            if mine.exists() and mine.stat().st_size:
                with mine.open("rb") as _fh:
                    _fh.seek(-1, 2)
                    _needs_nl = _fh.read(1) != b"\n"
            with mine.open("a", encoding="utf-8") as f:
                if _needs_nl:
                    f.write("\n")
                f.write(json.dumps(asdict(ev)) + "\n")
            if self.path.stem in ("attest", "log"):
                try:
                    from engram import axes as _axes
                    from engram.store import Store

                    # ⚠️ THE TWO CHAINS HAVE DIFFERENT LAYOUTS — `_store_root` is the one home of that.
                    store = Store(self._store_root())
                    if self.path.stem == "attest":
                        _axes.note_event(store, ev)
                    else:
                        # 92.4% of log events cannot affect the axes. Keeping the stamp
                        # current across those is what stops a hot chain invalidating a cold cache.
                        _axes.note_log_event(store, ev)
                except Exception as exc:   # noqa: BLE001
                    from engram import logs as _logs
                    _logs.swallowed("chain", "updating the derived trust axes", exc)
        return ev

    def append_unless(self, kind: str, page: str, content: str, ts: str | None = None, *,
                      present, wait_s: float | None = None) -> "Event | None":
        """Append unless `present(events)` holds — decided UNDER the lock, so two racing writers seal once."""
        return self.append(kind, page, content, ts, _unless=present, wait_s=wait_s)

    def verify(self) -> bool:
        """True iff EVERY device's chain recomputes exactly (tamper-evident)."""
        return self.check()[0]

    def each(self):
        """Every record of this chain from ONE pass over each device's file, keeping nothing — for a reader
        that asks one thing of each record and needs no chain afterwards. File order per device, never the
        merged order `events()` gives; a line that is not a record is skipped, as everywhere.
        """
        for f in self._device_files():
            for _lineno, _raw, ev in _records(f):
                if ev is not None:
                    yield ev

    def check(self) -> "tuple[bool, int, list[tuple[Path, int, str]]]":
        """`(verifies, records, torn lines)` from ONE pass over each device's file, keeping nothing."""
        ok, records, torn = True, 0, []
        for f in self._device_files():
            prev, i = GENESIS, 0
            for lineno, raw, ev in _records(f):
                if ev is None:
                    torn.append((f, lineno, raw.decode(errors="replace").rstrip("\r\n")[:80]))
                    continue
                expect = _event_hash(ev.seq, ev.kind, ev.page, ev.content_hash, ev.ts, prev, ev.hlc)
                if not (ev.seq == i and ev.prev_hash == prev and ev.this_hash == expect):
                    ok = False
                prev, i, records = ev.this_hash, i + 1, records + 1
        return ok, records, torn

    def sealed_keys(self) -> set[tuple[str, str]]:
        """Every `(page, content_hash)` pair the chain carries, from ONE read."""
        return {(e.page, e.content_hash) for e in self.events()}

    def sealed(self, page: str, content: str) -> bool:
        """Has this exact page-content been sealed?"""
        return (page, content) in self.sealed_keys()


def verify_all(store) -> list[dict]:
    """Verify EVERY chain the store has — `[{name, ok, events, torn}]`."""
    out = []
    for name in store.chain_names():
        chain = store.chain_for(name)
        try:
            ok, records, torn_at = chain.check()       # one pass, nothing kept: the sweep counts, it does not read
            torn = [(str(f.relative_to(store.root)), ln) for f, ln, _ in torn_at]
        except Exception as exc:  # silent-ok: REPORTED in the row — `ok=False` and the exception text in `torn`; a sweep names, never dies
            records, ok, torn = 0, False, [(f"{name}: {type(exc).__name__}: {exc}", 0)]
        out.append({"name": name, "ok": ok, "events": records, "torn": torn})
    # A chain the store's OWN records say must exist, and which does not, is a fault — deleting it is not "fewer
    # chains". The FORMAT file is sealed on `store`; every saved page is sealed on `log` at save.
    # Before this, deleting `chains/` passed as soon as any other chain survived (found when `log` began to fill at save).
    names = {r["name"] for r in out}
    from engram import storefmt as _storefmt
    expected = []
    if (Path(store.root) / _storefmt.FORMAT_FILE).exists():
        expected.append("store")
    if store.pages_dir.is_dir() and any(store.pages_dir.glob("*.md")):
        expected.append("log")
    for name in expected:
        if name not in names:
            out.append({"name": name, "ok": False, "events": 0, "torn": [], "missing": True})
    return out


def all_ok(report: list[dict]) -> bool:
    """`True` only when EVERY chain verifies AND none has a torn line."""
    return bool(report) and all(r["ok"] and not r["torn"] for r in report)
