"""Retiring a page: it is no longer true, so it leaves recall. It is moved, never deleted, and the
reason is sealed.
"""
from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

RETIRE_KIND = "retire"
#: Packs the newer page's name and the reason into the event, as `attest` packs its fields: a control character no
#: name and no sentence holds.
SEP = "\x1f"

RETIRED, RENAMED = "retired", "renamed"


class Departure(NamedTuple):
    """Why a name has no page: `how` is `RETIRED` or `RENAMED`; `to` is the page that took its place, when
    one did.
    """
    how: str
    when: str
    reason: str
    to: str


def _retired_path(root: Path, name: str) -> Path:
    from engram.frames import RETIRED_DIR
    return Path(root) / RETIRED_DIR / f"{name}.md"


def move_out(root: Path, name: str) -> Path:
    """Move `pages/<name>.md` to `retired/<name>.md`, bytes unchanged, and say where it went
    (`frames.keep_in_retired`: an older copy kept under that name goes beside it first, so `unretire`
    brings back this one).
    """
    from engram.frames import keep_in_retired
    return keep_in_retired(root, Path(root) / "pages" / f"{name}.md")


def retire(root: Path, page: str, reason: str, by: str = "") -> dict:
    """Retire `page` for `reason`; `by` names the newer page that replaces it. `{"kept": where the bytes
    are, "links_moved": links now leading to `by`}`. Refuses, before anything moves, a retirement with
    no reason, a page that does not exist, and a `by` that is not a page.
    """
    from engram import pending, rename as _rename, secrets
    from engram.chain import Chain
    from engram.store import Store
    reason = secrets.redact(" ".join(str(reason or "").split()))[0]      # it is sealed, so never with a credential
    if not reason:
        raise ValueError("a retirement needs its reason: --reason \"<why this page is no longer true>\"")
    store = Store(Path(root))
    if not (store.pages_dir / f"{page}.md").exists():
        raise FileNotFoundError(f"no page named {page!r}")
    links_moved = 0
    if by:
        if by == page:
            raise ValueError("a page cannot be replaced by itself")
        if not (store.pages_dir / f"{by}.md").exists():
            raise FileNotFoundError(f"no page named {by!r} to replace it")
        links_moved = _rename.rename_many(store, [(page, by)], into_existing=True)["links_moved"]
        kept = _retired_path(store.root, page)
    else:
        kept = move_out(store.root, page)
    Chain(store.log_path).append(RETIRE_KIND, page, f"{by}{SEP}{reason}")
    pending.owe_index(store.root, page)
    return {"kept": kept, "links_moved": links_moved}


def unretire(root: Path, page: str) -> Path:
    """Undo a retirement: the page is back in `pages/`, and the log says the name is its own page again."""
    from engram import dedupe, pending
    from engram.store import Store
    store = Store(Path(root))
    if not _retired_path(store.root, page).exists():
        raise FileNotFoundError(f"{page!r} is not a retired page: there is nothing to bring back")
    dedupe.unmerge(store.root, page)
    pending.owe_index(store.root, page)
    return store.pages_dir / f"{page}.md"


def departed(store) -> dict[str, Departure]:
    """`{name: Departure}` for every name whose page left `pages/` by a sealed event and has not come back:
    one read of the log, in the one order every device agrees on. The last statement about a name
    decides.
    """
    from engram.chain import Chain
    from engram.rename import RENAME_KIND, _SEP as _RENAME_SEP
    gone: dict[str, Departure] = {}
    for ev in Chain(store.log_path).events():
        if ev.kind == RENAME_KIND and _RENAME_SEP in (ev.page or ""):
            old, new = ev.page.split(_RENAME_SEP, 1)
            gone.pop(new, None)                           # the name a page arrived under is a page again
            if old != new:
                gone[old] = Departure(RENAMED, ev.ts, "", new)
        elif ev.kind == RETIRE_KIND:
            to, _, reason = str(ev.content_hash).partition(SEP)
            gone[ev.page] = Departure(RETIRED, ev.ts, reason, to)
        elif ev.kind == "verify":
            gone.pop(ev.page, None)                       # sealed again under this name, after it left
    return gone


def notice(store, name: str) -> str | None:
    """What opening a name says, after the name, when its page was retired or merged away on this device,
    or `None`. Asked only for a name with no page; a name with no copy in `retired/` costs one look at
    the folder and no read of the log.
    """
    if not _retired_path(store.root, name).exists():
        return None
    why = departed(store).get(name)
    if why is None:
        return None
    said = (f"retired on {why.when[:10]}: {why.reason}." if why.how == RETIRED
            else f"merged into another page on {why.when[:10]}.")
    lead = f" [[{why.to}]] replaced it: engram ask \"{why.to}\"" if why.to else ""
    return (f"{said}{lead}\n"
            f"Its text is kept, out of recall. To bring it back: engram retire {name} --undo\n")


def apply_at_pull(root: Path, gone: dict[str, Departure]) -> list[str]:
    """Move out every page this device still holds that the log, as it stands after a pull, says was
    RETIRED. A page renamed or merged on another device is left: its text lives on under the other name
    there, and whether this device's copy says the same is the merge's question (`dedupe`), not a
    move's.
    """
    moved = []
    for name, why in sorted(gone.items()):
        if why.how == RETIRED and (Path(root) / "pages" / f"{name}.md").exists():
            move_out(root, name)
            moved.append(f"pages/{name}.md")
    if moved:
        from engram import pending
        for rel in moved:                                # each one: a page leaves the answers while its row is owed
            pending.enqueue(root, Path(rel).stem, ["index"])
        pending.kick(root)
    return moved
