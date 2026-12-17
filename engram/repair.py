"""`engram repair` — quarantine what a failed write left, seal the fact, never delete a byte."""
from __future__ import annotations

from engram import portable as _portable_rename

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from engram.chain import Chain
from engram.store import Store

TORN_TAIL_KIND = "torn-tail-quarantined"
PAGE_KIND = "page-quarantined"
SIDECAR_SUFFIX = ".torn"


@dataclass(frozen=True)
class Action:
    what: str            # "chain-tail" · "page" · "refuse"
    chain: str           # chain name, or "" for a page
    path: Path
    line: int            # first torn line (chains), 0 for pages
    torn: bytes          # exactly what would be moved
    why: str


def _torn_tail_offset(raw: bytes, first_torn_line: int) -> int:
    """Byte offset where the torn region begins: the start of line `first_torn_line` (1-based)."""
    parts = raw.split(b"\n")
    return sum(len(parts[i]) + 1 for i in range(first_torn_line - 1))


def plan(store: Store) -> list[Action]:
    """Everything `repair` would do, computed from the store's own tolerant readers — ONE definition of
    *torn* (`Chain._read`) and ONE of *unreadable* (`Store._admit`), never a second parser here.
    """
    out: list[Action] = []
    for name in store.chain_names():
        chain = store.chain_for(name)
        for f in chain._device_files():
            chain._read(f)
            torn = sorted(ln for _, ln, _ in Chain._TORN.get(f, []))
            if not torn:
                continue
            raw = f.read_bytes()
            nonempty = [i for i, ln in enumerate(raw.split(b"\n"), 1) if ln.strip()]
            complete = [i for i in nonempty if i not in torn]
            last_complete = complete[-1] if complete else 0
            mid = [ln for ln in torn if ln < last_complete]
            if mid:
                out.append(Action("refuse", name, f, mid[0], b"",
                                  f"torn line MID-file at line {mid[0]} with sealed records after it "
                                  f"- that is loss, not a failed append; cutting there would destroy "
                                  f"every record that follows. Needs a human."))
                continue
            off = _torn_tail_offset(raw, torn[0])
            out.append(Action("chain-tail", name, f, torn[0], raw[off:],
                              f"torn TAIL at line {torn[0]} ({len(raw) - off} bytes) - a write that never "
                              f"completed; nothing sealed depends on it"))
    for name, why in store.unreadable_pages():
        p = store.pages_dir / f"{name}.md"
        if p.exists():
            out.append(Action("page", "", p, 0, p.read_bytes(), why))
    return out


def describe(a: Action, *, dry: bool) -> str:
    verb = "would " if dry else ""
    if a.what == "refuse":
        return f"repair: REFUSED chain {a.chain} - {a.path.name}: {a.why}"
    if a.what == "chain-tail":
        return (f"repair: chain {a.chain} - {verb}move {len(a.torn)} torn byte(s) at {a.path.name}:{a.line} "
                f"-> {a.path.name}{SIDECAR_SUFFIX}, cut the chain at its last complete record, and seal "
                f"`{TORN_TAIL_KIND}` on the {a.chain} chain")
    return (f"repair: page {a.path.name} - {verb}quarantine ({a.why}) -> {a.path.name}{SIDECAR_SUFFIX} "
            f"and seal `{PAGE_KIND}` on the main log")


def apply(store: Store, actions: list[Action]) -> int:
    """Perform every safe action. Returns the number REFUSED (non-zero = a human is needed)."""
    refused = 0
    for a in actions:
        if a.what == "refuse":
            refused += 1
            continue
        digest = hashlib.sha256(a.torn).hexdigest()
        sidecar = a.path.with_name(a.path.name + SIDECAR_SUFFIX)
        if a.what == "chain-tail":
            raw = a.path.read_bytes()
            off = _torn_tail_offset(raw, a.line)
            with sidecar.open("ab") as fh:
                fh.write(f"# quarantined from {a.path.name}:{a.line} sha256={digest}\n".encode())
                fh.write(raw[off:] + b"\n")
            with a.path.open("r+b") as fh:
                fh.truncate(off)
            Chain._CACHE.pop(a.path, None); Chain._TORN.pop(a.path, None)
            store.chain_for(a.chain).append(TORN_TAIL_KIND, str(a.path.relative_to(store.root)), digest)
        else:
            _portable_rename.replace(a.path, sidecar)   # move-ok: a torn file set aside as evidence
            log = store.chain_for("log")
            log._device_dir().mkdir(parents=True, exist_ok=True)
            log.append(PAGE_KIND, a.path.stem, digest)
    return refused
