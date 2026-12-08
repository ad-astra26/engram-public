"""THE ONE PLACE THAT DECIDES WHETHER FRAMING WORK MAY BE SCHEDULED."""
from __future__ import annotations

from pathlib import Path

from engram import paths as _paths


def may_queue(root) -> bool:
    """Is framing work allowed to be scheduled at all? The single definition."""
    # ⚠️ `Path.root` EXISTS and is "/" — a bare `getattr(root, "root", root)` silently turned every
    # Path into the filesystem root, so the gate read a config that was not there and answered
    # False for everything. Narrow the coercion to things that are NOT already a path.
    if not isinstance(root, (str, Path)):
        root = getattr(root, "root", root)      # a Store carries its own root
    from engram import config
    return bool(config.load(root).frames_enabled)


#: the trace size each session was last checkpointed at (`internal_store`, machine-local: traces are too).
_CHECKPOINT_KEY = "framing_checkpoint_bytes"


def record_checkpoint(session_id: str, root: "Path | None" = None) -> None:
    """remember the trace size this session was checkpointed at, so the growth fallback measures from the
    LAST checkpoint, whoever made it (the terminal's compaction or the fallback itself).
    """
    from engram import config as _config, trace as _trace
    from engram.sync import internal_store as _internal
    try:
        size = _trace.path_for(session_id).stat().st_size
        _internal.update(root or _config.default_store(), _CHECKPOINT_KEY, lambda rec: {**rec, session_id: size})
    except Exception as exc:                  # noqa: BLE001 — a missing record only makes the fallback fire earlier
        from engram import logs as _logs
        _logs.swallowed("frames_gate", f"recording the checkpoint of {session_id[:8]}", exc, advisory=True)


def enqueue_checkpoint(session_id: str, project: str, *, problem: str):
    """Enqueue ONE `session-checkpoint` — the ONE producer of that record. Returns the queue id or `None`."""
    from engram import queue as _queue
    return _queue.enqueue(_queue.SESSION_CHECKPOINT, {"session": session_id, "project": project}, problem=problem,
                          session=session_id)


def checkpoint_due(root: Path) -> list[str]:
    """the terminal-agnostic fallback, on the slow lane: enqueue a `session-checkpoint` for every OPEN
    session whose trace FILE has grown by `[frames] checkpoint_trace_bytes` since its last checkpoint
    (no record ⇒ since 0, so a long session never framed is checkpointed at once). Costs a `stat` per
    open session and no model call.
    """
    from engram import frames as _frames, queue as _queue, trace as _trace
    from engram.sync import internal_store as _internal
    step = _frames.settings(root)["checkpoint_trace_bytes"]
    seen = _internal.read(root, _CHECKPOINT_KEY) or {}
    due: list[str] = []
    from engram import session as _session_live
    for sid, project in sorted(_session_live.live(root).items()):       # the one rule
        try:
            size = _trace.path_for(sid).stat().st_size
        except OSError:                       # silent-ok: an open session with no trace yet has nothing to frame
            continue
        if size - int(seen.get(sid, 0)) < step:
            continue
        if enqueue_checkpoint(sid, project, problem=f"session {sid[:8]} grew past its checkpoint; frame what it has finished"):
            record_checkpoint(sid, root)
            due.append(sid)
    return due


def queue_session(root: Path, session_id: str, project: str, *, problem: str = "") -> bool:
    """Queue ONE `session-to-frame` job, or refuse because framing is disabled."""
    if not may_queue(root):
        return False
    from engram import queue as _queue
    return bool(_queue.enqueue(
        _queue.SESSION_TO_FRAME, {"session": session_id, "project": project},
        problem=problem or f"session {session_id[:8]} digested; frames not built yet"))


DEFAULT_DAYS = 60


def _session_date(root: Path, session_id: str):
    """The `date` this session STARTED, from our own sealed session chain — or `None`."""
    from datetime import date as _date
    try:
        from engram.chain import Chain
        from engram.store import Store
        from engram import session as _session
        for s in _session.sessions_from(Chain(Store(root).chain_path("session"))):
            if s.id == session_id and s.start:
                return _date.fromisoformat(s.start[:10])
    except Exception:                  # silent-ok: an unreadable chain falls back to the page mtime
        return None
    return None


FRAMABLE_FIDELITIES: tuple[str, ...] = ("full", "live")


#: how long framing waits for a session's arc before framing without one.
ARC_GRACE_HOURS = 24


def _session_age_hours(root: Path, session_id: str, page: Path) -> float:
    """Hours since the session's discussion page last changed — the session's last recorded activity."""
    import time
    try:
        return (time.time() - page.stat().st_mtime) / 3600
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("frames_gate", f"age of {page.name}", exc, advisory=True)
        return 0.0


def framable(root: Path, days: int = DEFAULT_DAYS, project: str | None = None) -> list[tuple[str, str]]:
    """`(session_id, project)` for migrated sessions that should be framed — newest first."""
    from datetime import date, timedelta

    from engram import arc as _arc
    from engram import frames as _frames
    from engram.store import Store

    store = Store(root)
    cutoff = date.today() - timedelta(days=days)
    out: list[tuple[float, str, str]] = []
    for page in (root / "pages").glob("discussion-*.md"):
        head = _paths.read_head(page, 900)
        if not head.startswith("---"):
            continue
        fm = head.split("---", 2)[1]
        fields = dict(l.split(":", 1) for l in fm.splitlines() if ":" in l)
        if fields.get("fidelity", "").strip() not in FRAMABLE_FIDELITIES:
            continue                                  # degraded: no tool record to frame from
        sid = fields.get("session", "").strip()
        proj = (fields.get("projects", "").strip().strip("[]") or "").split(",")[0].strip()
        if not sid or (project and proj != project):
            continue
        if _frames.framing_attempts(root, sid) >= _frames.FRAMING_MAX_ATTEMPTS:
            continue
        when = _session_date(root, sid) or date.fromtimestamp(page.stat().st_mtime)
        if when < cutoff:
            continue
        # WAIT FOR THE ARC: the drafter judges `open_at_end` from it. A session with no arc yet is
        # framed only after `ARC_GRACE_HOURS`, so the arc-less (4 of 47 arc-era sessions) never starve.
        if _arc.page_of(root, proj, sid) is None and _session_age_hours(root, sid, page) < ARC_GRACE_HOURS:
            continue
        # clause 5: a JOINED page is framed only by frames built up to its head (`through:` on the page).
        # pass the page in hand — `needs_framing` would otherwise scan every page to find it, per page.
        if not _frames.needs_framing(root, store, sid, through=fields.get("through", "").strip(), page=page):
            continue
        out.append((when.toordinal(), sid, proj))   # sort key: the session's own date
    return [(sid, proj) for _mt, sid, proj in sorted(out, reverse=True)]


QUEUE_CEILING = 3


def top_up(root: Path, ceiling: int = QUEUE_CEILING) -> list[str]:
    """Fill the framing queue to `ceiling`, and no further. Returns the session ids enqueued."""
    from engram import queue as _queue

    if not may_queue(root):
        return []
    waiting = sum(1 for r in _queue.pending(_queue.READY)
                  if r.get("type") == _queue.SESSION_TO_FRAME)
    room = ceiling - waiting
    if room <= 0:
        return []
    return enqueue_framing(root, limit=room)


DISTIL_CEILING = 10


def top_up_distil(root: Path, ceiling: int = DISTIL_CEILING) -> list[str]:
    """Queue frames that never got their engram, up to `ceiling` waiting."""
    from engram import frames as _frames, queue as _queue
    if not may_queue(root):
        return []
    waiting = sum(1 for r in _queue.pending(_queue.READY)
                  if r.get("type") == _queue.FRAME_DISTIL)
    room = ceiling - waiting
    if room <= 0:
        return []
    done: list[str] = []
    for frame, proj in _frames.undistilled(root)[:room]:
        if _queue.enqueue(_queue.FRAME_DISTIL, {"frame": frame, "project": proj},
                          problem=f"frame {frame} has no engram yet"):
            done.append(frame)
    return done


def enqueue_framing(root: Path, days: int = DEFAULT_DAYS, project: str | None = None,
                    limit: int | None = None) -> list[str]:
    """Queue each framable session for the WORK lane. Returns the session ids enqueued."""
    from engram import queue as _queue

    todo = framable(root, days, project)
    if limit is not None:
        todo = todo[:limit]
    done: list[str] = []
    for sid, proj in todo:
        from engram import frames_gate as _gate
        if _gate.queue_session(root, sid, proj,
                               problem=f"migrated session {sid[:8]} has no frames"):
            done.append(sid)
    return done
