"""Renaming a page — append the change, never rewrite the past."""
from __future__ import annotations

from engram import portable as _portable_rename

import itertools
import os
import pathlib
import re
from pathlib import Path

from engram.chain import Chain, content_hash

#: Packs `old` and `new` into one event's `page` field. Chosen over "→" because a page name is
#: arbitrary text and an arrow is typeable; a control character is not.
from engram import attest as _attest

_SEP = "\x1f"

RENAME_KIND = "rename"


def record(store, old: str, new: str) -> None:
    """Seal the identity change itself, so the history is followable rather than lost."""
    Chain(store.log_path).append(RENAME_KIND, f"{old}{_SEP}{new}", content_hash(f"{old}->{new}"))


def rename_map(store) -> dict[str, str]:
    """former name → CURRENT name, with multi-hop chains already collapsed."""
    try:
        from engram import axes as _axes
        if _axes.is_current(store):
            cached = _axes.renames(store.root)
            if cached:
                return cached
    except Exception as exc:                        # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("rename", "reading the cached rename map (falling back to the chain)", exc)

    direct: dict[str, str] = {}
    for ev in Chain(store.log_path).events():
        if ev.kind == RENAME_KIND and _SEP in (ev.page or ""):
            old, new = ev.page.split(_SEP, 1)
            direct[old] = new
    resolved: dict[str, str] = {}
    for old in direct:
        seen, cur = {old}, direct[old]
        while cur in direct and cur not in seen:      # `cur not in seen` — a cycle must not hang a read
            seen.add(cur)
            cur = direct[cur]
        resolved[old] = cur
    return resolved


def canonical(name: str, mapping: dict[str, str]) -> str:
    """The name a page is known by NOW. Applied wherever a sealed `page` field is read."""
    return mapping.get(name, name)


def _file_hash(path: Path) -> str:
    """The seal identity of a page ON DISK — `page_hash` without loading the whole store."""
    import hashlib
    h = hashlib.sha256()
    with Path(path).open("r", encoding="utf-8") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), ""):          # 64 K characters: ≤ 256 KB as a str
            h.update(chunk.encode("utf-8"))
    return h.hexdigest()


def _live_attestations(store, hashes: dict[Path, str]) -> dict[Path, list[str]]:
    """`{path: [attest payloads]}` for attestations bound to each path's CURRENT content."""
    from engram.chain import Chain

    events = list(Chain(store.chain_path("attest")).events())
    refuted = {(e.page, e.content_hash) for e in events if e.kind == "refute"}
    mapping = rename_map(store)
    from engram import attest as _attest_k
    _kind_of = _attest_k.kind_reader(store.root)
    by_hash: dict[str, list[str]] = {}
    for ev in events:
        if ev.kind != "attest" or (ev.page, ev.content_hash) in refuted:
            continue
        _a = _attest.decode(ev.content_hash)
        if not _a.page_hash or _attest.weight(_a, lambda _p=ev.page: _kind_of(_p)) < 2:
            continue
        by_hash.setdefault((canonical(ev.page, mapping), _a.page_hash), []).append(ev.content_hash)
    out: dict[Path, list[str]] = {}
    for path, h in hashes.items():
        payloads = by_hash.get((canonical(path.stem, mapping), h))
        if payloads:
            out[path] = payloads
    return out


#: Every `· carried across rename X -> Y` suffix a claim has accumulated. Stripped before comparing,
#: so ONE claim annotated 252 times is recognised as one claim.
_ANNOTATION = re.compile(r"(?: · carried across rename [^·]*)+$")


def _carry_attestations(store, carried: dict[Path, list[str]], renamed: tuple[str, str]) -> int:
    """Re-seal each carried attestation against the page's NEW content hash."""
    from engram.chain import Chain

    old, new = renamed
    chain = Chain(store.chain_path("attest"))
    sealed = 0
    for path, payloads in carried.items():
        target = path if path.exists() else path.with_name(f"{new}.md")
        if not target.exists():
            continue                      # the page moved somewhere this function does not know about
        fresh = _file_hash(target)
        _seen: set = set()
        for payload in payloads:
            _a = _attest.decode(payload)
            _base = _ANNOTATION.sub("", _a.evidence)
            _key = (_a.method, _a.source_hash, _base)
            if _key in _seen:
                continue
            _seen.add(_key)
            chain.append("attest", target.stem, _attest.encode(
                _a.method,
                f"{_base} · carried across rename {old} -> {new}",
                fresh,                                         # bind to the new bytes
                _a.source_hash))
            sealed += 1
    return sealed


_LINK_LINE = re.compile(r"^links:\s*\[([^\]]*)\]")
_WIKI = re.compile(r"\[\[([^\]]+)\]\]")


def _lines(path: Path):
    """A page's lines, streamed — bytes decoded with `surrogateescape`, so writing them back is byte-exact."""
    with Path(path).open("rb") as fh:
        for raw in fh:
            yield raw.decode("utf-8", errors="surrogateescape")


def _references(path: Path) -> set:
    """Every name `path` links to — its `[[wikilinks]]` and any `links: [...]` line — streamed, never held."""
    refs: set = set()
    for line in _lines(path):
        if "[[" in line:
            refs.update(m.group(1).strip() for m in _WIKI.finditer(line))
        if line.startswith("links:"):
            m = _LINK_LINE.match(line)
            if m:
                refs.update(x.strip() for x in m.group(1).split(","))
    refs.discard("")
    return refs


def _split_head(path: Path):
    r"""`(head, rest)`: the text before the frontmatter's closing fence — the first line after the first one
    that starts with `---`, as `text.partition("\n---")` split it — and an iterator over the rest, from
    that fence on. `rest` is `None` when there is no such line (then `head` is the whole page). The head
    is small; the rest is never held.
    """
    it = _lines(path)
    head = []
    for i, line in enumerate(it):
        if i > 0 and line.startswith("---"):
            return "".join(head), itertools.chain([line], it)
        head.append(line)
    return "".join(head), None


def _write_lines(path: Path, chunks, only_if=None) -> bool:
    """Stream `chunks` into `path` through the ONE write-aside home (`store.atomic_write_stream`), encoded
    back byte-exact. With `only_if`, the file is replaced only when it answers true once the chunks are
    spent; True when written.
    """
    from engram.paths import atomic_write_stream
    staged: list = []

    def _encoded():
        for c in chunks:
            yield c.encode("utf-8", errors="surrogateescape")
        staged.append(True)

    if only_if is None:
        atomic_write_stream(path, _encoded(), private=True)
        return True
    import shutil

    from engram.paths import partial_path
    # the scratch directory is named by the one grammar — a `tempfile` name here was a `tmpXXXX` directory beside
    # the pages that a killed run left forever; this one the sweep removes once its writer is gone.
    scratch = partial_path(Path(path))
    scratch.mkdir(mode=0o700)
    try:
        probe = scratch / Path(path).name
        atomic_write_stream(probe, _encoded(), private=True)
        if not only_if():
            return False
        _portable_rename.replace(probe, path)   # staged-rename: published only if `only_if()` still holds; same filesystem
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return True


def rename_page(store, old: str, new: str) -> int:
    """Rename ONE page, keeping its history and its inbound links. Returns links rewritten."""
    return rename_many(store, [(old, new)])["links_moved"]


def rename_many(store, pairs, *, into_existing: bool = False) -> dict:
    """Rename N pages in ONE pass over the store. Returns `{"renamed", "links_moved", "pages_read"}`."""
    pairs = [(o, n) for o, n in pairs if o != n]
    if not pairs:
        return {"renamed": 0, "links_moved": 0, "pages_read": 0}

    # ── validate the WHOLE batch first ───────────────────────────────────────────────────────────
    seen_new: dict[str, str] = {}
    for old, new in pairs:
        if not (store.pages_dir / f"{old}.md").exists():
            raise FileNotFoundError(f"no page named {old!r}")
        if into_existing:
            if not (store.pages_dir / f"{new}.md").exists():
                raise FileNotFoundError(f"cannot merge {old!r} into {new!r}: no page named {new!r}")
            continue
        if (store.pages_dir / f"{new}.md").exists():
            raise FileExistsError(f"cannot rename {old!r} → {new!r}: that name is taken")
        if new in seen_new:
            raise FileExistsError(f"two renames target {new!r}: {seen_new[new]!r} and {old!r}")
        seen_new[new] = old

    mapping = dict(pairs)
    referrers: dict[pathlib.Path, set] = {}
    hashes: dict[pathlib.Path, str] = {}
    pages_read = 0
    for path in sorted(store.pages_dir.glob("*.md")):
        refs = _references(path)
        pages_read += 1
        stem = path.stem
        hit = (refs & mapping.keys()) | ({stem} if stem in mapping else set())
        if hit:
            referrers[path] = hit
            hashes[path] = _file_hash(path)
    carried = _live_attestations(store, hashes)

    # ── move the files ───────────────────────────────────────────────────────────────────────────
    renamed = 0
    moved_paths: dict[pathlib.Path, pathlib.Path] = {}
    retired: set[pathlib.Path] = set()
    for old, new in pairs:
        src, dst = store.pages_dir / f"{old}.md", store.pages_dir / f"{new}.md"
        if into_existing:
            from engram.frames import RETIRED_DIR
            gone = store.root / RETIRED_DIR / src.name
            gone.parent.mkdir(parents=True, exist_ok=True)
            src.replace(gone)   # move-ok: MOVED, never deleted: `dedupe.unmerge` moves it back
            retired.add(src)
            renamed += 1
            continue
        pages_read += 1
        _named = re.compile(rf"^name:\s*{re.escape(old)}\s*$")
        _done = [False]

        def _rename_line(line: str, _named=_named, _done=_done, _new=new) -> str:
            if _done[0] or not _named.match(line.rstrip("\n")):
                return line
            _done[0] = True                       # the FIRST `name:` line only, as `re.sub(count=1)` did
            return f"name: {_new}" + line[len(line.rstrip("\n")):]
        _write_lines(dst, (_rename_line(line) for line in _lines(src)))
        src.unlink()
        moved_paths[src] = dst
        renamed += 1

    # ── rewrite inbound links, touching ONLY the pages that referenced something ─────────────────
    links_moved = 0
    scans = 0                       # the cost is REPORTED, so a regression is visible
    for path, olds in referrers.items():
        if path in retired:
            continue                              # the duplicate itself keeps its bytes as they were, in `retired/`
        path = moved_paths.get(path, path)
        if not path.exists():
            continue
        pages_read += 1
        _alt = "|".join(re.escape(o) for o in sorted(olds, key=len, reverse=True))
        wiki = re.compile(r"\[\[(" + _alt + r")\]\]")
        fm = re.compile(r"(?m)(?<=[\[,\s])(" + _alt + r")(?=[\],\s]|$)")
        # the head (up to the frontmatter's closing `---`, as `partition("\n---")` split it) is small and held;
        # the body is STREAMED. With `links:` in the head, the list regex runs on the head and the wikilink one on the
        # body; without, the wikilink one runs on every line. Same rules, never the whole page in memory.
        head, rest = _split_head(path)
        moved = [0]

        def _wiki(line: str) -> str:
            if "[[" not in line:
                return line
            out, n = wiki.subn(lambda m: f"[[{mapping[m.group(1)]}]]", line)
            moved[0] += n
            return out

        if rest is not None and "links:" in head:
            head, hn = fm.subn(lambda m: mapping[m.group(1)], head)
            moved[0] += hn
            scans += 2
            chunks = itertools.chain([head], (_wiki(line) for line in rest))
        else:
            scans += 1
            chunks = (_wiki(line) for line in itertools.chain([head], rest or ()))
        changed = _write_lines(path, chunks, only_if=lambda: moved[0] > 0)
        links_moved += moved[0] if changed else 0

    # ── seal each identity change, then carry the attestations ──────────────────────────────────
    for old, new in pairs:
        record(store, old, new)
    _by_old = {store.pages_dir / f"{o}.md": (o, n) for o, n in pairs}
    _batch = (f"{len(pairs)} pages", "a batch rename")
    for _src, _payloads in carried.items():
        if _src in retired:
            continue                              # the duplicate's attestations attest ITS bytes, never the survivor's
        _pair = _by_old.get(_src, _batch)
        _carry_attestations(store, {moved_paths.get(_src, _src): _payloads}, _pair)
    return {"renamed": renamed, "links_moved": links_moved, "pages_read": pages_read,
            "scans": scans}
