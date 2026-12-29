"""The work a save OWES but never waits for — queued, drained in the background, and read by recall
meanwhile.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

FILE = ".pending-derive.jsonl"          # dot-named: never synced (`sync.engine.is_syncable`), never a page
LOCK = ".pending-derive.lock"
#: A pending line older than this is the corpus fault `saves-not-derived` — a queue nobody drains is a failure.
STALE_S = 15 * 60.0


def path(root) -> Path:
    return Path(root) / FILE


@contextlib.contextmanager
def _locked(root):
    """Appends and the drain's rewrite are serialised, so a save landing mid-drain is never lost."""
    from engram.chain import _lock, _unlock
    lf_path = Path(root) / LOCK
    lf_path.parent.mkdir(parents=True, exist_ok=True)
    with lf_path.open("a+") as lf:
        _lock(lf)
        try:
            yield
        finally:
            _unlock(lf)


def seal_now(store, page_path: Path) -> int:
    """Seal the page as it is on disk NOW — the `verify` record `daemon.seal_changed` would otherwise write
    on the next slow tick (it finds it sealed and does not seal it again). Returns the seal's sequence
    number.
    """
    from engram.chain import Chain
    from engram.store import page_hash, parse_page
    page = parse_page(Path(page_path))
    ev = Chain(store.log_path).append("verify", page.name, page_hash(page))
    return ev.seq


def store_of(page_path: Path) -> Path:
    """The store a page file belongs to: the parent of the `pages/` directory that holds it (a page may sit
    in a subfolder of `pages/`, as the superarc pages do).
    """
    for parent in Path(page_path).parents:
        if parent.name == "pages":
            return parent.parent
    raise ValueError(f"not a page: {page_path} is not inside a store's pages/ directory")


REFUSE, WRITER = "refuse", "writer"


def write_page(page_path: Path, content, *, credentials: str, private: bool = False) -> int:
    """🔑 THE ONE WAY product code writes a page: the bytes, atomically, then SEALED on the `log` chain at
    those bytes (`seal_now`). Returns the seal's sequence number.
    """
    from engram.paths import atomic_write_stream
    from engram.store import Store
    if credentials == REFUSE:
        if not isinstance(content, str):
            raise TypeError("a deliberate save is one text: the door cannot judge a stream it has not read")
        from engram import secrets as _secrets
        _secrets.refuse(content)                 # raises before a byte is written or sealed; fails closed
    elif credentials != WRITER:
        raise ValueError(f"credentials must be pending.REFUSE or pending.WRITER, got {credentials!r}")
    page_path = Path(page_path)
    store = Store(store_of(page_path))
    if isinstance(content, (str, bytes)):
        atomic_write_stream(page_path, (content,), private=private)
    else:
        atomic_write_stream(page_path, content, private=private)
    return seal_now(store, page_path)


def enqueue(root, page: str, ops: list[str], **extra) -> None:
    """Owe `ops` for `page` — one JSON line. `extra` carries what an op needs later (e.g. `context` texts)."""
    from engram import paths
    row = {"page": page, "ops": list(ops), "at": time.time(), **extra}
    with _locked(root):
        paths.append_line(path(root), json.dumps(row, sort_keys=True))


def owe_index(root, page: str) -> None:
    """The one call for a writer whose page owes only its index row ( 7): queue it, and with no daemon,
    start the drain. Every write path that used to call `build_index` itself goes through here.
    """
    enqueue(root, page, ["index"])
    kick(root)

def entries(root) -> list[dict]:
    p = path(root)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue                                   # silent-ok: a torn line costs one entry; the next drain rewrites
    return out


def pending_pages(root) -> list[str]:
    """The pages written but not yet derived — what recall must read directly."""
    return sorted({e["page"] for e in entries(root) if e.get("page")})


def oldest_age_s(root) -> float | None:
    es = entries(root)
    return (time.time() - min(float(e.get("at") or time.time()) for e in es)) if es else None


def drain(root) -> dict:
    """Run every owed op ONCE per batch, then remove exactly the lines processed ( 4). Idempotent."""
    p = path(root)
    with _locked(root):
        raw = p.read_bytes() if p.exists() else b""
    todo = entries(root)
    if not todo:
        return {"pages": 0}
    from engram import logs
    done: dict[str, int] = {}

    def _run(what: str, fn) -> None:
        try:
            fn()
            done[what] = done.get(what, 0) + 1
        except Exception as exc:                       # noqa: BLE001 — one failing op never strands the rest
            logs.swallowed("pending", f"deriving {what}", exc, advisory=False)

    links = {(e["session"], e["project"]) for e in todo if "links" in e.get("ops", []) and e.get("session")}
    for session, project in sorted(links):
        from engram import arc as _arc
        _run("links", lambda s=session, pr=project: _arc.refresh_links(root, s, pr))
    arcs = {(e["session"], e["project"]) for e in todo if "arc-derive" in e.get("ops", []) and e.get("session")}
    for session, project in sorted(arcs):          # the arc's FACTUAL half, re-derived (`arc.refresh`)
        from engram import arc as _arc
        _run("arc-derive", lambda s=session, pr=project: _arc.refresh(root, s, pr))
    supers = {e["project"] for e in todo if "superarc" in e.get("ops", []) and e.get("project")}
    for project in sorted(supers):
        from engram import superarc as _superarc
        _run("superarc", lambda pr=project: _superarc.build(root, pr))
    for e in todo:
        for c in e.get("context") or []:              # each text carries its OWN src (a seed has none — never relabelled)
            from engram import context as _context
            _run("context", lambda t=c["text"], pg=e["page"], src=c.get("src"):
                 _context.remember(root, t, [pg], scrub=lambda x: x, **({"src": src} if src else {})))
    if any("index" in e.get("ops", []) for e in todo):
        from engram.store import Store
        _run("index", lambda: Store(root).build_index())
    audits = [e for e in todo if "dedup-audit" in e.get("ops", [])]
    if audits:                                         # 4 — the save's indexed check, audited by the full one
        from engram import authoring as _authoring
        _run("dedup-audit", lambda: _authoring.audit_duplicates(root, audits))
    # the idf memos of index states that have moved on are never read again; keep what is current.
    from engram import router as _router
    _run("idf-prune", lambda: _router.prune_idf(root))
    with _locked(root):                                # keep what was appended while we worked
        now = p.read_bytes() if p.exists() else b""
        rest = now[len(raw):] if now.startswith(raw) else now
        from engram.paths import atomic_write_stream
        if rest.strip():
            atomic_write_stream(p, (rest,), private=True)
        else:
            p.unlink(missing_ok=True)
    return {"pages": len({e["page"] for e in todo}), **done}


def _daemon_running(root) -> bool:
    from engram import procs
    try:
        pid, started = (int(f) for f in (Path(root) / "daemon.pid").read_text(encoding="utf-8").split()[:2])
    except (OSError, ValueError):
        return False                                   # silent-ok: no record — no daemon
    return procs.still_running(pid, started)


def kick(root) -> bool:
    """With no daemon to drain the queue, start a detached `engram derive-pending` ( 4). Returns whether it
    did. `ENGRAM_DERIVE_KICK=off` (the test suite's default) leaves the queue for an explicit drain.
    """
    if os.environ.get("ENGRAM_DERIVE_KICK", "").lower() == "off" or _daemon_running(root):
        return False
    from engram import release
    try:
        release.spawn_engram(root, "derive-pending")
        return True
    except OSError as exc:
        from engram import logs
        logs.swallowed("pending", "starting the background drain", exc, advisory=False)
        return False
