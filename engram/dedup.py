"""The duplicate check's index — an EXACT inverted index of what `authoring.covers` reads."""
from __future__ import annotations

import contextlib
import json
import os
import zlib
from pathlib import Path

DIR = ".dedup"                      # dot-named: never synced (`sync.engine.is_syncable`), never a page
SHARDS = 256
#: 🚨 Bump when WHAT IS INDEXED changes — the tokeniser, the stopwords, how much of the body is the lede — never when
#: the pages do. The stamps below cannot see a change to the derivation itself: a cache keyed on its inputs alone
#: serves the old values after the logic changes.
VERSION = "1"


def namespaces() -> tuple[str, ...]:
    """The namespaces a save can be checked in: those that hold an AUTHORABLE kind. Read from the schema,
    never a list — `save_typed` refuses every other kind before it asks about duplicates, so no other
    namespace is ever looked up (`frames` and `episodes` are 9,365 of this box's 18,284 pages, and no
    save is compared against one).
    """
    from engram import schema
    from engram.store import namespace_of

    return tuple(sorted({namespace_of(kind) for kind, spec in schema.TYPES.items() if spec.authorable}))


def _dir(store) -> Path:
    return store.root / DIR


def _shard(token: str) -> str:
    return f"tok-{zlib.crc32(token.encode('utf-8')) % SHARDS:03d}.json"


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None                                # silent-ok: an absent or torn part of DERIVED state — the caller rebuilds or falls back


def _derived() -> "list[str]":
    """"""
    from engram import schema

    return sorted(schema.derived_views())


def _pages(d: Path) -> "dict | None":
    """`pages.json`'s page map when it is this derivation's — else `None`: no usable index for that
    namespace.
    """
    head = _read(d / "pages.json")
    if (not isinstance(head, dict) or head.get("v") != VERSION or head.get("derived") != _derived()
            or not isinstance(head.get("pages"), dict)):
        return None
    return head["pages"]


@contextlib.contextmanager
def _one_writer(store):
    """ONE index writer at a time, across processes — the store's own OS lock (`chain._lock`: released by
    the kernel if the holder dies). A second build WAITS here for the first one's sync (0.1–0.4 s; 2.3 s
    for a whole rebuild); a save never takes this lock — it only reads.
    """
    from engram.chain import _lock, _unlock

    d = _dir(store)
    d.mkdir(exist_ok=True, mode=0o700)             # owner-only by construction, never by the umask of the day
    with os.fdopen(os.open(d / "lock", os.O_RDWR | os.O_CREAT, 0o600), "a+") as lf:
        _lock(lf)
        try:
            yield
        finally:
            _unlock(lf)


def _stamp_now(store, fn: str) -> "tuple[int, int] | None":
    try:
        st = (store.pages_dir / fn).stat()
    except OSError:
        return None                                # silent-ok: no such file now — the caller treats that as "not as indexed"
    return st.st_mtime_ns, st.st_size


def tokens_of(summary: str, lede: str) -> "tuple[set[str], set[str]]":
    """`(summary's distinctive tokens, summary + lede's)` — the two sets `authoring.covers` compares a text
    against, built by the expressions it uses. The index holds exactly these, so a count from it IS the
    comparison's.
    """
    from engram.advise.core import _distinctive

    return _distinctive(summary), _distinctive((summary + " " + lede).strip())


def sync(store, pages) -> dict:
    """Bring the index to what `pages` says — called by `Store.build_index` with every page it holds:
    `(file name, (mtime_ns, size), Page, lede or None)`, the stamps taken at the START of that build.
    """
    from engram.store import namespace_of

    want: dict[str, dict[str, tuple]] = {ns: {} for ns in namespaces()}
    ns_of: dict[str, "str | None"] = {kind: None for kind in _derived()}   # a derived view is in no namespace's index
    for fn, stamp, pg, lede in pages:
        if pg.kind not in ns_of:                   # per KIND, asked once: this loop sees every page of the store
            try:
                ns_of[pg.kind] = namespace_of(pg.kind)     # `namespace_of`, never the schema's list: a legacy kind still reads
            except Exception:                      # silent-ok: a kind with no namespace is in no namespace's index
                ns_of[pg.kind] = None
        ns = ns_of[pg.kind]
        if ns in want:
            want[ns][fn] = (tuple(stamp), pg, lede)
    out = {"indexed": 0, "dropped": 0, "rebuilt": []}
    with _one_writer(store):
        for ns, wanted in want.items():
            _sync_namespace(store, ns, wanted, out)
    return out


def _sync_namespace(store, ns: str, wanted: dict, out: dict) -> None:
    """One namespace's index brought to `wanted` — called under the writer's lock, so `pages.json` and
    `reserved` are read and written by nobody else meanwhile.
    """
    from engram.paths import atomic_write

    d = _dir(store) / ns
    have = _pages(d)
    fresh = have is None
    if fresh:                                      # none yet, another derivation's, or torn: start clean, ids from 0
        (d / "pages.json").unlink(missing_ok=True)         # FIRST: never a moment where old postings are still named
        if d.is_dir():
            for p in d.iterdir():
                p.unlink(missing_ok=True)
        have = {}
        out["rebuilt"].append(ns)
    changed = [fn for fn, (stamp, _pg, _lede) in wanted.items()
               if fn not in have or (tuple(have[fn][5:7]) != stamp and _stamp_now(store, fn) != tuple(have[fn][5:7]))]
    gone = {fn for fn in have if fn not in wanted and _stamp_now(store, fn) != tuple(have[fn][5:7])}
    if not fresh and not changed and not gone:
        return
    d.mkdir(exist_ok=True, mode=0o700)
    reserved = _read(d / "reserved")
    first = (int(reserved) + 1) if isinstance(reserved, int) else 0
    if changed:                                    # BEFORE any posting: an id handed out is never handed out again
        atomic_write(d / "reserved", json.dumps(first + len(changed) - 1), private=True)
    moved = set(changed)
    new_pages = {fn: row for fn, row in have.items() if fn not in moved and fn not in gone}
    add: dict[str, dict[str, list[int]]] = {}
    for pid, fn in enumerate(changed, start=first):
        _stamp, pg, lede = wanted[fn]
        in_summary, in_body = tokens_of(pg.summary, pg.lede if lede is None else lede)
        new_pages[fn] = [pid, pg.name, pg.kind, len(in_summary), len(in_body), _stamp[0], _stamp[1]]
        for token in in_body:
            add.setdefault(_shard(token), {}).setdefault(token, []).append(pid * 2 + (token in in_summary))
    live = {row[0] for row in new_pages.values()}
    for shard, postings in add.items():
        current = _read(d / shard)
        kept: dict[str, list[int]] = {}
        for token, codes in (current if isinstance(current, dict) else {}).items():
            alive = [c for c in codes if (c >> 1) in live]     # a rewritten shard sheds what no page names any more
            if alive:
                kept[token] = alive
        for token, codes in postings.items():
            kept.setdefault(token, []).extend(codes)
        atomic_write(d / shard, json.dumps(kept, separators=(",", ":")), private=True)
    # LAST — the commit: until this lands, every posting written above belongs to an id nothing names.
    atomic_write(d / "pages.json", json.dumps({"v": VERSION, "derived": _derived(), "pages": new_pages},
                                              separators=(",", ":")), private=True)
    out["indexed"] += len(changed)
    out["dropped"] += len(gone)


def shared(store, tokens: "set[str]", namespace: str) -> "dict[str, tuple] | None":
    """What a text's distinctive `tokens` share with every page of `namespace`, read from the index: `{file
    name: (name, kind, n_summary, n_body, shared_with_summary, shared_with_body, (mtime_ns, size))}` for
    each page sharing at least one token — a page absent from the result shares none, and scores 0 in
    `covers`.
    """
    if namespace not in namespaces():
        return None
    d = _dir(store) / namespace
    pages = _pages(d)
    if pages is None:
        return None
    by_id = {row[0]: (fn, row) for fn, row in pages.items()}
    counts: dict[int, list[int]] = {}
    shards: dict[str, dict] = {}
    for token in tokens:
        name = _shard(token)
        if name not in shards:
            path = d / name
            got = _read(path)
            if got is None and path.exists():
                return None                        # a shard that is THERE and unreadable: the index cannot answer
            shards[name] = got if isinstance(got, dict) else {}
        for code in shards[name].get(token, ()):
            pid = code >> 1
            if pid in by_id:                       # a posting no page names is a previous version's: ignored
                hit = counts.setdefault(pid, [0, 0])
                hit[1] += 1
                hit[0] += code & 1
    out: dict[str, tuple] = {}
    for pid, (in_summary, in_body) in counts.items():
        fn, row = by_id[pid]
        out[fn] = (row[1], row[2], row[3], row[4], in_summary, in_body, (row[5], row[6]))
    return out
