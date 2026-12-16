"""The reconciliation LADDER — a sync may never silently discard an edit."""
from __future__ import annotations

from engram import portable as _portable_rename

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path

#: Where the ancestor lives. A leading dot keeps it out of the sync set by construction —
#: `engine.is_syncable` refuses any path with a dotted part — so the base can never itself be
#: replicated, which would make one machine's ancestor another machine's, and the merges nonsense.
BASE_DIR = ".sync-base"


# ── the ancestor ─────────────────────────────────────────────────────────────────────────────────

def base_path(store_root: Path, rel: str) -> Path:
    """One file per synced path, addressed by a hash of the PATH (not the content)."""
    h = hashlib.sha256(rel.encode("utf-8")).hexdigest()
    return Path(store_root) / BASE_DIR / h[:2] / h


def base_get(store_root: Path, rel: str) -> bytes | None:
    p = base_path(store_root, rel)
    return p.read_bytes() if p.exists() else None


def base_set(store_root: Path, rel: str, content: bytes) -> None:
    """Record the reconciled state. Atomic, because a torn ancestor is worse than none."""
    p = base_path(store_root, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_bytes(content)
    _portable_rename.replace(tmp, p)


# ── frontmatter ──────────────────────────────────────────────────────────────────────────────────

def _split(doc: bytes) -> tuple[list[tuple[str, str]] | None, bytes]:
    """`(ordered frontmatter pairs, body)`, or `(None, doc)` when there is no frontmatter block."""
    text = doc.decode("utf-8", errors="surrogateescape")
    if not text.startswith("---\n"):
        return None, doc
    end = text.find("\n---\n", 3)
    if end == -1:
        return None, doc
    pairs = []
    for line in text[4:end + 1].splitlines():
        k, sep, v = line.partition(":")
        pairs.append((k.strip(), v.strip()) if sep else (line, None))
    return pairs, text[end + 5:].encode("utf-8", errors="surrogateescape")


def _join(pairs: list[tuple[str, str]], body: bytes) -> bytes:
    lines = [k if v is None else f"{k}: {v}" for k, v in pairs]
    return ("---\n" + "\n".join(lines) + "\n---\n").encode("utf-8") + body


def _merge_frontmatter(b, l, i) -> list[tuple[str, str]] | None:
    """Per-KEY 3-way. `None` when a key was changed differently on both sides."""
    bd, ld, idict = dict(b or []), dict(l or []), dict(i or [])
    out: list[tuple[str, str]] = []
    seen = set()
    for key, _ in (l or []) + (i or []):
        if key in seen:
            continue
        seen.add(key)
        lv, iv, bv = ld.get(key), idict.get(key), bd.get(key)
        if lv == iv:
            chosen = lv
        elif lv == bv:
            chosen = iv                     # only THEY changed it
        elif iv == bv:
            chosen = lv                     # only WE changed it
        else:
            return None                     # both changed it, differently
        if chosen is not None or key in ld or key in idict:
            out.append((key, chosen))
    return out


# ── the body ─────────────────────────────────────────────────────────────────────────────────────

def _merge_tool() -> str | None:
    """`git merge-file`, or `None`. A seam so a test can remove the tool and watch the ladder drop."""
    return shutil.which("git")


def _merge_body(base: bytes, local: bytes, incoming: bytes) -> bytes | None:
    """3-way via `git merge-file -p`. `None` on conflict (its exit code counts them)."""
    git = _merge_tool()
    if git is None:
        return None
    with tempfile.TemporaryDirectory() as d:
        paths = {}
        for name, blob in (("local", local), ("base", base), ("other", incoming)):
            paths[name] = Path(d) / name
            paths[name].write_bytes(blob)
        r = subprocess.run([git, "merge-file", "-p", "--diff3",
                            str(paths["local"]), str(paths["base"]), str(paths["other"])],
                           capture_output=True)
        # exit 0 = clean; >0 = that many conflicts; <0 = the tool itself failed
        return r.stdout if r.returncode == 0 else None


# ── the ladder ───────────────────────────────────────────────────────────────────────────────────

def reconcile(base: bytes | None, local: bytes, incoming: bytes) -> tuple[bytes | None, str]:
    """Reconcile one path. Returns `(merged_or_None, tier)`."""
    if local == incoming:
        return local, "identical"
    if base is not None and local == base:
        return incoming, "fast-forward"          # we have not touched it since the last sync
    if base is not None and incoming == base:
        return local, "local-ahead"              # they have not; keep ours
    if base is None:
        return None, "fork-no-ancestor"
    if _merge_tool() is None:
        return None, "fork-no-tool"

    bf, bb = _split(base)
    lf, lb = _split(local)
    incf, incb = _split(incoming)

    fm = _merge_frontmatter(bf, lf, incf)
    if fm is None and not (bf is None and lf is None and incf is None):
        return None, "fork"

    body = _merge_body(bb, lb, incb)
    if body is None:
        return None, "fork"

    return (_join(fm, body) if fm is not None else body), "merged"


# ── a merge is content-addressed by its PARENT PAIR ──────────────────────────────────────

def merge_id(a: bytes, b: bytes) -> str:
    """A stable id for "the merge of these two versions", **independent of which side is local**."""
    ha, hb = hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest()
    lo, hi = sorted((ha, hb))
    return hashlib.sha256(f"{lo}\x1e{hi}".encode()).hexdigest()[:32]


def merge_object_path(mid: str) -> str:
    """The reserved store-relative "path" a merge is published under."""
    return f"\x00merge/{mid}"
