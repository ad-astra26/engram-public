"""A vendor's key that was SAVED before the redactor knew its shape is taken out of what is saved."""
from __future__ import annotations

import mmap
from pathlib import Path
from typing import Iterator, NamedTuple


class Found(NamedTuple):
    path: Path
    whose: dict[str, int]                      # vendor -> how many keys stand there
    secret: str = ""                           # the stored secret whose own page holds a second value in plain text


def _files(root: Path) -> Iterator[Path]:
    from engram import paths
    from engram.advise import replay
    for d in ("pages", "retired"):
        yield from (p for p in sorted((root / d).rglob("*.md")) if not p.name.startswith("."))
    for d in (root / "context", root / "patterns", root / ".engram-internal", paths.private_home_path() / "queue"):
        yield from (p for p in sorted(d.rglob("*")) if p.suffix in (".json", ".jsonl", ".md") and p.is_file())
    today = replay.path_for(root).name
    yield from (p for p in sorted(replay.dir_for(root).glob("replay-*.jsonl")) if p.name != today)


def _holds_one(raw) -> bool:
    from engram import secrets, secrets_at_rest
    return secrets.holds_vendor_key(raw) or any(raw.find(v.encode("utf-8")) >= 0 for v in secrets_at_rest.known_values())


def _pieces(fh) -> Iterator[bytes]:
    """The file line by line; whole when it holds a stored value of several lines, which no single line
    would show.
    """
    from engram import secrets_at_rest
    several = [v.encode("utf-8") for v in secrets_at_rest.known_values() if "\n" in v]
    if several:
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as whole:
            if any(whole.find(v) >= 0 for v in several):
                yield whole[:]
                return
    yield from fh


def _lines(path: Path, tally: dict[str, int]) -> Iterator[bytes]:
    """The file with every key replaced by its category, piece by piece; a piece that holds none is its own
    bytes. A page's name and projects stay what they are: a password that is also a project's name may
    not rename the page.
    """
    from engram import secrets
    head = path.suffix == ".md"
    with path.open("rb") as fh:
        for n, raw in enumerate(_pieces(fh)):
            head = head and not (n and raw.rstrip() == b"---")
            if not (head and raw.startswith((b"name:", b"projects:"))) and _holds_one(raw):
                text, found = secrets.vendor_keys(raw.decode("utf-8", "surrogateescape"))
                text, n = secrets.stored_values(text)
                for who in found + ["stored secret"] * n:
                    tally[who] = tally.get(who, 0) + 1
                raw = text.encode("utf-8", "surrogateescape")
            yield raw


def left_alone(root: Path) -> list[tuple[Path, str]]:
    """What holds a key and may not be cleaned, each with why."""
    from engram import trace
    from engram.advise import replay
    root = Path(root)
    why = {replay.path_for(root): "it is still written today: run this again tomorrow"}
    why |= {p: "its session is still open, and takes it out when it ends" for p in sorted(trace.trace_dir().glob("*.jsonl"))}
    why |= {p: "it is sealed and cannot be changed, so make the key invalid where it was issued"
            for d in ("chains", "log") for p in sorted((root / d).rglob("*.jsonl"))}
    out = []
    for p, reason in why.items():
        if p.is_file() and p.stat().st_size:
            with p.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as whole:
                if _holds_one(whole):
                    out.append((p, reason))
    return out


def find(root: Path) -> list[Found]:
    """Every saved file that holds a vendor's key, and whose. The values are never returned. The page of a
    stored secret with a second value beside it is named and not cleaned: that may be the only copy of
    the one in use.
    """
    from engram import secrets_at_rest
    beside = {s.page: s.name for s in secrets_at_rest.stored(Path(root)) if s.beside}
    out = [Found(p, {}, name) for p, name in beside.items()]
    for p in _files(Path(root)):
        try:
            if not p.stat().st_size or p in beside:
                continue
        except FileNotFoundError:              # silent-ok: a record that was taken from the queue meanwhile
            continue
        with p.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as whole:
            if not _holds_one(whole):
                continue
        whose: dict[str, int] = {}
        for _line in _lines(p, whose):
            pass
        if whose:
            out.append(Found(p, whose))
    return out


class ChangedMeanwhile(RuntimeError):
    """The file was written by somebody else while it was being cleaned. It is left as they wrote it."""


def _unless_changed(path: Path) -> Iterator[bytes]:
    """The cleaned lines; raises after the last one when the file is no longer the one that was read, so
    the writer's rename never happens and nothing another process wrote is lost.
    """
    def _id():
        st = path.stat()
        return st.st_ino, st.st_size, st.st_mtime_ns
    was = _id()
    yield from _lines(path, {})
    if _id() != was:
        raise ChangedMeanwhile(path.name)


def clean(root: Path, path: Path) -> None:
    """Rewrite one file without its keys. A page goes through the one door of page writes, which seals its
    new bytes, and its index row follows; the size its framing read is moved with it, or the mark would
    read as a new turn.
    """
    from engram import context, frames, paths, pending
    root, path = Path(root), Path(path)
    if (root / "pages") not in path.parents:
        paths.atomic_write_stream(path, _unless_changed(path), private=not path.stat().st_mode & 0o077)
        if (root / "context") in path.parents:
            context.update_index_for(root, context.load_any(root, path.stem))
        return
    before = path.stat().st_size
    pending.write_page(path, _unless_changed(path), credentials=pending.WRITER)
    frames.page_rewritten(root, path, before)
    pending.owe_index(root, path.stem)
