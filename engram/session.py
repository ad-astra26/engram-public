"""Session time-sense — P2 (session-boundary sealing)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from engram.chain import Chain


#: The repo's field separator, as `cites.py`, `advise/ledger.py` and `rename.py` already use it.
SEP = "\x1f"

_BOUND_FIELDS = 5


@dataclass(frozen=True)
class Binding:
    """WHO owns a session — `(device_id, owner_pid, owner_started)`, never a pid alone."""
    device_id: str
    owner_pid: int
    owner_started: int


@dataclass(frozen=True)
class Session:
    id: str
    project: str
    start: str
    end: str | None
    #: The host's own id for this session. Its ONE job is finding that host's transcript
    #: file. Empty for a host that exports nothing.
    alias: str = ""
    #: `None` for every session sealed before opens carried their owner, and for any whose owner
    #: could not be read.
    #: Those resolve to `""` rather than being retro-attributed.
    binding: Binding | None = None
    #: The device that sealed the open — slot 2, written even when the OWNER is unreadable. An
    #: UNBOUND open is still found by `(device, alias)`, and `binding` alone cannot say whose device it was.
    device: str = ""


def _t(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def new_session_id() -> str:
    """A fresh session id — 16 CSPRNG bytes as hex, the pattern `device.py:_new_id` already proves."""
    import secrets
    return secrets.token_hex(16)


def encode_open(project: str, alias: str, device_id: str,
                owner_pid: int | None, owner_started: int | None) -> str:
    """The `session-open` payload. Always `_BOUND_FIELDS` fields, even when the owner is unknown."""
    return SEP.join([project, alias, device_id,
                     "" if owner_pid is None else str(owner_pid),
                     "" if owner_started is None else str(owner_started)])


def device_in(content: str) -> str:
    """The device that sealed this open — slot 2 of the five, bound or not. `""` for the legacy shape."""
    parts = content.split(SEP)
    return parts[2] if len(parts) == _BOUND_FIELDS else ""


def project_of(content: str) -> str:
    """The project — slot 0 in both the bound and the legacy shape. See `_BOUND_FIELDS`."""
    return content.split(SEP)[0]


def alias_in(content: str, page: str) -> str:
    """The host's id for this session."""
    parts = content.split(SEP)
    return parts[1] if len(parts) == _BOUND_FIELDS else page


def start_of(root, session_id: str) -> str:
    """When this session OPENED, from the sealed chain. `""` when unknown."""
    try:
        from engram.chain import Chain
        from engram.store import Store
        for s in sessions_from(Chain(Store(root).chain_path("session"))):
            if s.id == session_id:
                return s.start or ""
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("session", f"reading the start of {session_id[:8]}", exc, advisory=True)
    return ""


def started_at_all(root) -> dict[str, str]:
    """`{session: start}` for every session a discussion page or the chain dates — ONE pass."""
    import re
    from pathlib import Path
    from engram import paths as _paths
    out: dict[str, str] = {}
    for page in (Path(root) / "pages").glob("discussion-*.md"):
        head = _paths.read_head(page, 20000)
        sid = re.search(r"^session:\s*(\S+)\s*$", head, re.M)
        stamp = re.search(r"^###\s+(\d{4}-\d\d-\d\dT[\d:]+)", head, re.M)
        if sid and stamp:
            out[sid.group(1)] = stamp.group(1)
    try:
        for s in sessions_from(Chain(_store_of(root).chain_path("session"))):
            if s.id and s.start:
                out[s.id] = s.start
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("session", "reading session starts from the chain", exc, advisory=True)
    return out


def binding_of(content: str) -> Binding | None:
    """The owner binding, or `None` when this event carries none or carries an incomplete one."""
    parts = content.split(SEP)
    if len(parts) != _BOUND_FIELDS:
        return None
    _project, _alias, device_id, pid, started = parts
    if not (device_id and pid and started):
        return None
    try:
        return Binding(device_id, int(pid), int(started))
    except ValueError:
        return None


def project_for_session(root, session_id: str) -> str:
    """THE ONE DOOR to *"which project was this session?"* — open or closed."""
    from engram.chain import Chain as _Chain
    from engram.store import Store as _Store

    if not session_id:
        return ""
    for s in sessions_from(_Chain(_Store(root).chain_path("session"))):
        if s.id == session_id:
            return s.project or ""
    return ""


def sessions_from(chain: Chain) -> list[Session]:
    """Pair session-open/close events (by id) into Sessions; unclosed ones have end=None."""
    from engram import projects as _projects
    from engram.store import Store as _Store
    # a name merged into another is READ as the one that survived. Sealed rows stay as written.
    return _sessions_of(chain.events(), _projects.merged_into(_Store.root_of_chain(chain.path)))


def _sessions_of(events, names: "dict[str, str] | None" = None) -> list[Session]:
    """`sessions_from` over events already in hand — the door's `present` check runs it UNDER the chain's
    lock, on the events `append` read there, so the check and the append see the same chain.
    """
    events = list(events)
    names = names or {}
    moved = {e.page: e.content_hash for e in events if e.kind == ASSIGNED}   # chain order: the latest wins

    def _project(sid: str, content: str) -> str:
        """`names` (from `projects.merged_into`): applied HERE for the same reason the assignment is."""
        was = moved.get(sid) or project_of(content)
        return names.get(was, was)

    opens: dict[str, tuple[str, str]] = {}
    done: list[Session] = []
    for e in events:
        if e.kind == "session-open":
            opens[e.page] = (e.content_hash, e.ts)  # page=id, content_hash=the payload
            continue
        if e.kind == "session-close" and e.page in opens:
            content, start = opens.pop(e.page)
            done.append(Session(e.page, _project(e.page, content), start, e.ts,
                                alias_in(content, e.page), binding_of(content), device_in(content)))
    done.extend(Session(sid, _project(sid, content), start, None,
                        alias_in(content, sid), binding_of(content), device_in(content))
                for sid, (content, start) in opens.items())
    return sorted(done, key=lambda s: s.start)


#: a session's project, MOVED after its open (`engram project assign`): page = the session id,
#: content = the project. Sealed, never rewritten: the open's slot 0 stays what it was, and the latest of these wins.
ASSIGNED = "session-project"


def assign_project(root, session_id: str, project: str, at: str | None = None) -> str:
    """Seal `project` as `session_id`'s project from now on. Returns the project it had. The ONE writer of
    `ASSIGNED`.
    """
    chain = Chain(_store_of(root).chain_path("session"))
    was = next((s.project for s in sessions_from(chain) if s.id == session_id), None)
    if was is None:
        raise ValueError(f"no session {session_id!r} on this store's session chain")
    chain.append(ASSIGNED, session_id, project, at or datetime.now().isoformat())
    return was


def _open_on(chain: Chain, device_id: str) -> list[Session]:
    return [s for s in sessions_from(chain)
            if s.end is None and s.binding is not None and s.binding.device_id == device_id]


def resolve_binding(chain: Chain, device_id: str,
                    candidates: list[tuple[int, int]]) -> str:
    """WHICH SESSION owns this process — the minted id, or `""`. **Pure: no process API, no env.**"""
    by_owner: dict[tuple[int, int], Session] = {}
    for s in _open_on(chain, device_id):
        assert s.binding is not None                       # _open_on filtered on it
        key = (s.binding.owner_pid, s.binding.owner_started)
        if key not in by_owner or s.start > by_owner[key].start:
            by_owner[key] = s
    for candidate in candidates:
        hit = by_owner.get(candidate)
        if hit is not None:
            return hit.id
    return ""


def minted_for_alias(chain: Chain, device_id: str, host_id: str) -> str:
    """The minted id of the OPEN session on this device whose alias is `host_id`, else `""`."""
    s = _alias_open(sessions_from(chain), device_id, host_id)
    return s.id if s else ""


def ended_for_alias(chain: Chain, device_id: str, host_id: str) -> str:
    """The newest session sealed on this device under `host_id` — iff it is CLOSED — else `""`."""
    if not host_id:
        return ""
    best: Session | None = None
    for s in sessions_from(chain):
        if s.alias == host_id and s.device == device_id and (best is None or s.start > best.start):
            best = s
    return best.id if best is not None and best.end else ""


def _alias_open(sessions: list[Session], device_id: str, host_id: str) -> "Session | None":
    """The OPEN session sealed on `device_id` under `host_id`, bound or not — the latest start wins. Pure."""
    if not host_id:
        return None
    best: Session | None = None
    for s in sessions:
        if s.end is None and s.alias == host_id and s.device == device_id \
                and (best is None or s.start > best.start):
            best = s
    return best


def canonical_for(chain: Chain, device_id: str, host_id: str) -> str:
    """The minted id for `host_id` on this device — OPEN **or CLOSED** — else `""`."""
    if not host_id:
        return ""
    best: Session | None = None
    for s in sessions_from(chain):
        if s.alias == host_id and binding_of_device(s) == device_id:
            if best is None or s.start > best.start:
                best = s
    return best.id if best else ""


RACE_GRACE_S = 5.0

SENTINELS = frozenset({"", "unknown"})


def _local(stamp: str) -> datetime | None:
    """`stamp` on the chain's clock — naive LOCAL time. Trace stamps are UTC (`…Z`), chain and telemetry
    stamps local; one instant must give one answer, so an aware stamp is converted. Unparseable ⇒
    `None`.
    """
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None                       # silent-ok: the caller answers "" for a row it cannot place in time
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


def resolve_at(chain: Chain, device_id: str, value: str, at: str) -> str:
    """The session an OLD row belongs to — by the time it was written, never by recency."""
    if not value or value in SENTINELS:
        return ""
    sessions = sessions_from(chain)
    if any(s.id == value for s in sessions):
        return value
    when = _local(at)
    if when is None:
        return ""
    mine = [s for s in sessions if s.alias == value and binding_of_device(s) == device_id]
    grace = timedelta(seconds=RACE_GRACE_S)
    for n, s in enumerate(mine):                       # `sessions_from` is sorted by start
        lo = _t(s.start) - grace
        hi = _t(mine[n + 1].start) - grace if n + 1 < len(mine) else None
        if s.end is not None:
            closed = _t(s.end) + grace
            hi = closed if hi is None else min(hi, closed)
        if lo <= when and (hi is None or when < hi):
            return s.id
    return ""


def binding_of_device(s: "Session") -> str:
    """The device a session was opened on, or `""` when it is unbound."""
    return s.binding.device_id if s.binding else ""


def legacy_open(chain: Chain, host_id: str) -> bool:
    """True iff an OPEN session was sealed under `host_id` itself, with no binding: a session from before
    opens carried their owner.
    """
    return any(s.end is None and s.binding is None and s.id == host_id
               for s in sessions_from(chain))


def alias_of(chain: Chain, session_id: str) -> str:
    """The host id recorded for `session_id`, or `""` if this chain has no such session."""
    for s in sessions_from(chain):
        if s.id == session_id:
            return s.alias
    return ""


def duration_seconds(s: Session) -> float | None:
    return (_t(s.end) - _t(s.start)).total_seconds() if s.end else None


def overlaps(a: Session, b: Session) -> bool:
    """Two CLOSED sessions ran in parallel iff their [start,end] intervals intersect."""
    if not (a.end and b.end):
        return False
    return _t(a.start) < _t(b.end) and _t(b.start) < _t(a.end)


def parallel_pairs(sessions: list[Session]) -> list[tuple[str, str]]:
    return [(a.id, b.id) for i, a in enumerate(sessions) for b in sessions[i + 1:] if overlaps(a, b)]


#: the event that joins a dead-owned session to the session its conversation went on in.
#: `page` = the predecessor, `content` = the successor. Sealed ONCE, by derivation or by an authored verb.
CONTINUES = "session-continues"
#: a sealed continuation found FALSE (a hand run's ancestry sealed one). The link stays sealed as
#: history; `successors`, the one reader of `CONTINUES`, stops joining the pair. `content_hash` = `<successor>SEP<reason>`.
RETRACTED = "session-continues-retracted"

SEAL_WAIT_S = 2.0


def successors(chain: Chain) -> dict[str, str]:
    """`{predecessor: successor}` — the FIRST link sealed for a session wins; a later duplicate changes
    nothing. A link with a `RETRACTED` for the same pair joins nothing: every reader of a continuation
    reads it HERE.
    """
    events = chain.events()
    retracted = {(e.page, e.content_hash.split(SEP, 1)[0]) for e in events if e.kind == RETRACTED}
    out: dict[str, str] = {}
    for e in events:
        if e.kind == CONTINUES and e.page not in out and (e.page, e.content_hash) not in retracted:
            out[e.page] = e.content_hash
    return out


def retract_continuation(chain: Chain, predecessor: str, successor: str, reason: str) -> None:
    """Seal that the continuation `predecessor → successor` is FALSE. Refused unless that link was sealed:
    a retraction corrects history, it never writes a new one. Idempotent — a second retraction of the
    pair is a no-op.
    """
    events = chain.events()
    if not any(e.kind == CONTINUES and e.page == predecessor and e.content_hash == successor for e in events):
        raise ValueError(f"no continuation {predecessor} → {successor} was ever sealed — nothing to retract")
    if any(e.kind == RETRACTED and e.page == predecessor and e.content_hash.split(SEP, 1)[0] == successor
           for e in events):
        return
    from engram import secrets
    chain.append(RETRACTED, predecessor, f"{successor}{SEP}{secrets.redact(reason)[0]}", datetime.now().isoformat())


def predecessor_of(chain: Chain, session_id: str) -> str:
    """The session this one CONTINUES, or `""` — the inverse of `successors`."""
    return next((p for p, s in successors(chain).items() if s == session_id), "")


def continuation_head(chain: Chain, session_id: str) -> str:
    """The LAST session of the conversation `session_id` belongs to. Itself when nothing continues it."""
    succ, seen = successors(chain), {session_id}
    while session_id in succ and succ[session_id] not in seen:
        session_id = succ[session_id]
        seen.add(session_id)
    return session_id


def heads_of(chain: Chain) -> dict[str, str]:
    """`{member: head}` for every session that continues into another. A head is not a key."""
    succ = successors(chain)
    out: dict[str, str] = {}
    for p in succ:
        h, seen = p, {p}
        while h in succ and succ[h] not in seen:
            h = succ[h]
            seen.add(h)
        out[p] = h
    return out


def chain_of(chain: Chain, session_id: str) -> list[str]:
    """The conversation `session_id` belongs to: every session of it, EARLIEST first, the head LAST."""
    heads = heads_of(chain)
    head = heads.get(session_id, session_id)
    others = [m for m, h in heads.items() if h == head and m != head]
    if not others:
        return [head]
    start = {s.id: s.start or "" for s in sessions_from(chain)}
    return sorted(others, key=lambda m: (start.get(m, ""), m)) + [head]


def conversation_open(chain: Chain, session_id: str) -> str:
    """When the CONVERSATION `session_id` belongs to opened: the earliest `start` among `chain_of` — `""`
    when unknown. A turn said before it belongs to another conversation, so a continuation keeps its
    dead predecessor's tail (it is this conversation's) while a session resumed after a close takes none
    of its predecessor's.
    """
    members = set(chain_of(chain, session_id))
    starts = [s.start for s in sessions_from(chain) if s.id in members and s.start]
    return min(starts) if starts else ""


def record_of(chain: Chain, session_id: str) -> "Session | None":
    """One session's record, or `None` — so a single lookup does not re-spell the scan again."""
    return next((s for s in sessions_from(chain) if s.id == session_id), None)


def continues_on(root, chain: Chain, rec: "Session") -> bool:
    """Does this session's conversation go on in a successor that is NOT over?"""
    head = continuation_head(chain, rec.id)
    if head == rec.id:
        return False
    h = record_of(chain, head)
    return h is not None and not is_over(root, h)


def is_over(root, rec: "Session") -> bool:
    """Is this session finished — by a sealed close, or because its OWNER is gone and nothing continues it?"""
    if rec.end:
        return True
    if continues_on(root, Chain(_store_of(root).chain_path("session")), rec):
        return False
    return owner_gone(rec)


#: said beside a session that is not counted as running although it was active inside the window.
OWNER_GONE = "its process is gone"


def owner_gone(rec: "Session") -> bool:
    """Is the process that owned this session KNOWN to be gone? The one question `is_over` and the liveness
    view ask.
    """
    from engram import device
    b = rec.binding
    if not b or not b.owner_pid or b.device_id != device.device_id():
        return False
    from engram.advise import adapters
    return adapters.get().owner_alive(b) is False


def _store_of(root):
    from engram.store import Store
    return Store(root)


def _continued(root, chain: Chain, device_id: str, x: str) -> str:
    """The session a hook for `x` belongs to NOW. Never raises: it rides every hook."""
    try:
        head = continuation_head(chain, x)
        if head != x:
            return head                                   # already linked: no process-table read at all
        rec = record_of(chain, x)
        if rec is None or rec.end or not rec.binding or rec.binding.device_id != device_id:
            return x
        from engram.advise import adapters
        ad = adapters.get()
        if ad.owner_alive(rec.binding) is not False:
            return x                                      # alive (a parallel session), or cannot tell
        y = resolve_binding(chain, device_id, ad.owner_candidates())   # ~9 ms, only for a dead owner
        if not y or y == x:
            return x
        from engram.chain import ChainBusy, ReadOnlyChain
        try:
            chain.append_unless(CONTINUES, x, y, datetime.now().isoformat(),
                                present=lambda evs: any(e.kind == CONTINUES and e.page == x for e in evs),
                                wait_s=SEAL_WAIT_S)
        except ReadOnlyChain:  # silent-ok: a fenced measurement run DERIVES the link but may never seal it
            return y
        except ChainBusy:
            from engram import logs as _logs
            _logs.swallowed("session", "sealing a session continuation",
                            ChainBusy(f"the session chain was busy for {SEAL_WAIT_S}s — the link is "
                                      f"derived and the next hook will seal it"), advisory=True)
            return x
        return continuation_head(chain, x)                # follow what is SEALED, if a racer sealed first
    except Exception as exc:                              # noqa: BLE001 — a resolver may never break a hook
        from engram import logs as _logs
        _logs.swallowed("session", "following a session's continuation", exc, advisory=True)
        return x


# ── THE DOOR — the one place a session comes into existence ──────────────────────────────────────

ENSURE_WAIT_S = 5.0

#: The door could not answer — no host id in the payload, or the chain's lock was held past `ENSURE_WAIT_S`. The
#: hook then writes NOTHING session-keyed, and this row is the count: in normal operation it is **0**,
#: which is the build's reversal measurement. One of `telemetry.DEGRADE_EVENTS`.
IDENTITY_DEGRADED_EVENT = "identity-degraded"

MINTED_EVENT = "session-minted"


def _project_for_mint(root, cwd) -> str:
    """The project a session is SEALED with, at the moment it is minted: by the naming rules, through
    `projects.session_project` (the one namer; `resolve` is the same function). Never `""`.
    """
    from pathlib import Path as _Path
    from engram import projects as _projects
    return _projects.session_project(root, cwd if cwd else _Path.cwd())


def _cannot_answer(root, host_id: str, why: str) -> None:
    """The door did not answer. Counted ONCE, here, so no caller has to remember to."""
    from engram import telemetry as _telemetry
    _telemetry.record_degraded(_store_of(root), IDENTITY_DEGRADED_EVENT, session="",
                               host_session=host_id or "", why=why)


def ensure(root, host_id: str, *, cwd: str | None, adapter, source: str = "",
           project: str | None = None, at: str | None = None) -> str:
    """THE DOOR — engram's id for the session this host id names, OPENING it if no hook has yet."""
    from engram import device
    from engram.chain import ChainBusy, ReadOnlyChain
    if not host_id:
        _cannot_answer(root, "", "no host session id in the hook payload")
        return ""
    chain = Chain(_store_of(root).chain_path("session"))
    device_id = device.device_id()
    found = minted_for_alias(chain, device_id, host_id)
    if found:
        return _continued(root, chain, device_id, found)
    if legacy_open(chain, host_id):
        return host_id          # a legacy session still open, unbound: its SEALED id is the host's
    minted = new_session_id()
    owner = adapter.owner_binding()
    payload = encode_open(project or _project_for_mint(root, cwd), host_id, device_id,
                          owner[0] if owner else None, owner[1] if owner else None)
    try:
        sealed = chain.append_unless(
            "session-open", minted, payload, at or datetime.now().isoformat(),
            present=lambda evs: _alias_open(_sessions_of(evs), device_id, host_id) is not None,
            wait_s=ENSURE_WAIT_S)
    except ChainBusy:
        _cannot_answer(root, host_id, f"the session chain was busy for {ENSURE_WAIT_S}s — nothing was minted")
        return ""
    except ReadOnlyChain as exc:
        # A fenced measurement run may resolve, never mint: nothing exists to answer with.
        from engram import logs as _logs
        _logs.swallowed("session", "opening a session in a read-only process", exc, advisory=True)
        return ""
    if sealed is None:
        return minted_for_alias(chain, device_id, host_id)   # a racer minted it inside the lock; reads are lock-free
    from engram import telemetry as _telemetry
    _telemetry.record(_store_of(root), MINTED_EVENT,
                      {"session": minted, "source": source, "terminal": getattr(adapter, "name", "")})
    return minted


def current(root, host_id: str | None = None) -> str:
    """WHICH SESSION IS THIS — one resolver, for every event that attributes itself to a session."""
    from engram import device
    from engram.chain import Chain
    from engram.store import Store
    chain = Chain(Store(root).chain_path("session"))
    device_id = device.device_id()
    if host_id:
        minted = (canonical_for(chain, device_id, host_id)
                  or minted_for_alias(chain, device_id, host_id))
        if minted:
            # a session whose owner is gone follows the conversation into the session this
            # process owns. The ANCESTRY return below is untouched: it already answers with that session.
            return _continued(root, chain, device_id, minted)
        return host_id if legacy_open(chain, host_id) else ""
    from engram.advise import adapters
    return resolve_binding(chain, device_id, adapters.get().owner_candidates())


# ── LIVENESS IS POSITIVE, NEVER AN ABSENCE ──────────────────────────────────────────────

PRESUMED_DEAD_AFTER_S = 48 * 3600


def last_activity(*ids: str) -> float | None:
    """When any of these ids last DID something, as an mtime — or `None` if never observed working."""
    from engram import trace as _trace
    newest = None
    for i in ids:
        if not i:
            continue
        try:
            m = _trace.path_for(i).stat().st_mtime
        except OSError:                 # silent-ok: no trace for this id is a normal state
            continue
        newest = m if newest is None else max(newest, m)
    return newest


def presumed_dead_after_s(root) -> float:
    """The window, from config, so an operator can widen it without shipping a release."""
    try:
        from engram import config as _config
        hours = getattr(_config.load(root), "session_presumed_dead_after_hours", None)
        if hours:
            return float(hours) * 3600
    except Exception:                   # silent-ok: a bad config may not disarm the rule
        pass
    return PRESUMED_DEAD_AFTER_S


def live(root) -> dict:
    """`{session_id: project}` for every session that is ACTUALLY RUNNING — the ONE definition."""
    from engram.chain import Chain as _Chain
    ss = sessions_from(_Chain(_store_of(root).chain_path("session")))
    alive, _dead = split_by_liveness(root, [s for s in ss if s.end is None])
    return alive


def split_by_liveness(root, open_sessions, *, now: float | None = None):
    """`(live, presumed_dead)` — both `{session_id: project}`, from the open `Session` records."""
    import time as _time
    ts = now if now is not None else _time.time()
    window = presumed_dead_after_s(root)
    live, dead = {}, {}
    _chain = Chain(_store_of(root).chain_path("session"))
    _linked = set(successors(_chain))
    for s in open_sessions:
        if s.id in _linked and continues_on(root, _chain, s):
            continue
        if owner_gone(s):
            dead[s.id] = s.project
            continue
        seen = last_activity(s.id, getattr(s, "alias", "")) or 0.0
        try:
            seen = max(seen, _t(s.start).timestamp())
        except (ValueError, TypeError):  # silent-ok: an unparseable start falls back to the trace
            pass
        (live if seen and (ts - seen) <= window else dead)[s.id] = s.project
    return live, dead
