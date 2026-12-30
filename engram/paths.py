"""The private Engram directory, and the safe ways to open a file inside it."""
from __future__ import annotations

from engram import portable as _portable_rename

from engram import portable as _portable
import os
import sys
import tempfile
from pathlib import Path


def temp_roots(*, platform: "str | None" = None, environ=None) -> "set[Path]":
    """Every temp folder this machine has, RESOLVED."""
    platform = sys.platform if platform is None else platform
    env = os.environ if environ is None else environ
    found = [tempfile.gettempdir()] if environ is None else []
    found += [env[k] for k in ("TMPDIR", "TEMP", "TMP") if env.get(k)]
    if platform == "win32":
        found += [os.path.join(env[k], "Temp") for k in ("LOCALAPPDATA", "SystemRoot") if env.get(k)]
    else:
        found += [d for d in ("/tmp", "/var/tmp") if os.path.isdir(d)]
        if platform == "darwin":
            found.append("/private/var/folders")
    roots: set[Path] = set()
    for d in found:
        try:
            roots.add(Path(d).resolve())
        except (OSError, RuntimeError):
            continue          # silent-ok: a temp root that cannot be resolved is not a place anything can sit under
    return roots


def private_home_path() -> Path:
    """WHERE the private home is — `$ENGRAM_HOME`, else `~/.engram`. **Pure: creates nothing.**"""
    home = os.environ.get("ENGRAM_HOME")
    return Path(home).expanduser() if home else Path.home() / ".engram"


def private_home() -> Path:
    """The private home, guaranteed to exist and to be owner-only. The single definition."""
    d = private_home_path()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    d.chmod(0o700)
    return d


def open_private_append(path: Path):
    """Open `path` for appending, owner-only, **refusing to follow a symlink**."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _portable.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


#: ── THE WRITE-ASIDE: one staging grammar and one writer, for every module ─────────────────────────────
#: They live HERE, the lowest layer, so no module keeps a second grammar to dodge an import cycle (`paths` had one,
#: `<name>.<pid>.partial`, which the sweep could not read — its debris was never removed).

def partial_path(path: Path) -> Path:
    """The staging path for ONE writer of `path` — unique per writer, `.partial` by suffix."""
    return path.with_name(f"{path.name}.{os.getpid()}-{os.urandom(4).hex()}.partial")   # not `uuid`: +20-35 ms on the session-end signal


def atomic_write(path: Path, text: str, *, private: bool = False) -> None:
    """Write `text` so a concurrent reader sees the OLD file or the NEW one — never half of either."""
    atomic_write_stream(path, (text,), private=private)


def atomic_write_stream(path: Path, chunks, *, private: bool = False) -> None:
    """`atomic_write`, from an iterable of `str`/`bytes` chunks — so a page is written without ever being
    held whole (a checkpoint copies the old page's turns in chunks). The ONE home of the
    write-aside-then-rename shape; `atomic_write` is this with one chunk. 🔑 EVERY
    write-aside-then-rename comes here — a writer that names its own fixed temp file races a concurrent
    writer of the same file (one renames it away, the other's `os.replace` raises `FileNotFoundError`).
    `private=True` creates the temp file owner-only (0600) from its first byte, through
    `paths.open_private_write`, so the file renamed into place was never readable by anyone else.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = partial_path(path)
    try:
        with (open_private_write(tmp, binary=True) if private else tmp.open("wb")) as fh:
            for chunk in chunks:
                fh.write(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
        _portable_rename.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def append_line(path: "Path", text: str) -> None:
    """Append `text` as ONE line — never glued onto a torn tail."""
    needs_nl = False
    if path.exists() and path.stat().st_size:
        with path.open("rb") as probe:
            probe.seek(-1, 2)
            needs_nl = probe.read(1) != b"\n"
    with open_private_append(path) as fh:
        if needs_nl:
            fh.write("\n")
        fh.write(text + "\n")


def open_private_write(path: Path, *, binary: bool = False):
    """Open `path` for a truncating write, owner-only, **refusing to follow a symlink**."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _portable.O_NOFOLLOW, 0o600)
    _portable.fchmod(fd, 0o600)
    return os.fdopen(fd, "wb") if binary else os.fdopen(fd, "w", encoding="utf-8")   # `binary`: the streamed write


#: How much of a page file a FRONTMATTER read may touch. Frontmatter is the head of the file by
#: definition, and 4 KB is ~10x the longest we write — generous enough that the bound can never be
#: why a key is missed, small enough that the size of the BODY stops mattering.
HEAD_BYTES = 4096


def read_head(path: "Path", n: int = HEAD_BYTES) -> str:
    """The first `n` bytes of a file, for readers that only need its FRONTMATTER."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            return fh.read(n)
    except OSError:                        # silent-ok: an unreadable page is `doctor`'s store check
        return ""


FRAME_HEAD_MAX = 16_384

#: The line that ends a frame's slot block and begins its verbatim turns (`frames.render_turns` writes below it).
_TURNS_MARKER = "## Turns"

#: The line that begins a `discussion`'s verbatim transcript (`digest._header` writes below it). Which kind has which
#: raw section, and what a turn is inside it: `frames.RAW_SECTION`.
_TRANSCRIPT_MARKER = "## Transcript"


def _read_until(path: "Path", stop_after_frontmatter: bool) -> str:
    """Stream a page from its start: the frontmatter through its closing `---`, then (unless
    `stop_after_frontmatter`) the body up to — not including — the `## Turns` line. Never more than
    `FRAME_HEAD_MAX` bytes, and `""` for an unreadable file, as `read_head` answers.
    """
    out: list[str] = []
    size = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            in_front = False
            for i in range(FRAME_HEAD_MAX):                # a line is at least one byte, so this bound is never reached
                line = fh.readline()
                if not line:
                    break
                size += len(line.encode("utf-8", errors="replace"))
                if size > FRAME_HEAD_MAX:
                    break
                bare = line.rstrip("\r\n")
                if i == 0:
                    in_front = bare == "---"
                    if not in_front and stop_after_frontmatter:
                        return ""                  # no frontmatter at all
                elif in_front and bare == "---":
                    in_front = False
                    out.append(line)
                    if stop_after_frontmatter:
                        break
                    continue
                elif not in_front and bare == _TURNS_MARKER:
                    break
                out.append(line)
    except OSError:                        # silent-ok: an unreadable page is `doctor`'s store check
        return ""
    return "".join(out)


def read_frontmatter(path: "Path") -> str:
    """A page's WHOLE frontmatter block, delimiters included — read to its closing `---`, never to a byte
    count.
    """
    return _read_until(path, stop_after_frontmatter=True)


def read_frame_head(path: "Path") -> str:
    """What a `session-frame` IS without its transcript: the whole frontmatter and the slot block, up to
    `## Turns`.
    """
    return _read_until(path, stop_after_frontmatter=False)
