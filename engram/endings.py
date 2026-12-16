""""""
from __future__ import annotations

from engram import portable as _portable_rename

import json
import time
from pathlib import Path

#: Where the requests wait, under the private home (`paths.private_home_path`).
ENDING_DIRNAME = "run/ending"
#: A request still waiting this long is reported, never acted on ( 6).
ENDING_STALE_S = 600.0
#: How many backstop sessions one drain closes — each is a full teardown, and the fast lane is bounded by wall time.
BACKSTOP_PER_DRAIN = 3
#: A teardown that did not close (its digest failed: seals the close only after a good page) is not retried by
#: the drain within this — the slow lane's hourly catch-up retries at that pace, and a per-minute retry is a treadmill.
RETRY_AFTER_S = 3600.0


def write_request(payload: str) -> Path | None:
    """THE SIGNAL: the SessionEnd hook's payload, VERBATIM, to one request file — a temp name, then a
    rename, so the drain never reads half a request. Stdlib only: it runs on `engram.fastpath`'s branch,
    before any of engram loads, inside a terminal that kills its SessionEnd hook at ≈ 1.4 s. Never
    raises: a lost signal is caught by the owner-death backstop, a crashed hook is a red line in the
    user's terminal.
    """
    import os
    try:
        d = ending_dir()
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = f"{time.time_ns()}-{os.getpid()}"
        tmp = d / f".{name}.tmp"
        from engram import paths                       # stdlib-only: owner-only from the first byte
        with paths.open_private_write(tmp) as fh:
            fh.write(payload or "{}")
        _portable_rename.replace(tmp, d / f"{name}.json")
        return d / f"{name}.json"
    except Exception as exc:                           # noqa: BLE001 — the promise above; the backstop still closes it
        try:
            from engram import logs                    # only on this path: the fast branch stays stdlib-light
            logs.swallowed("endings", "writing the session-end request", exc, advisory=False)
        except Exception:                              # silent-ok: a failed log of a failed signal has nowhere to go
            pass
        return None


def ending_dir() -> Path:
    from engram import paths
    return paths.private_home_path() / ENDING_DIRNAME


def _attempt_marker(sid: str) -> Path:
    return ending_dir() / "attempted" / sid


def _recently_attempted(sid: str) -> bool:
    try:
        return time.time() - _attempt_marker(sid).stat().st_mtime < RETRY_AFTER_S
    except OSError:
        return False


def _tear_down(root, sid: str, transcript) -> bool:
    """One teardown, its attempt recorded first; True when the session is CLOSED after it."""
    from engram import cli, session
    from engram.chain import Chain
    from engram.store import Store
    m = _attempt_marker(sid)
    m.parent.mkdir(parents=True, exist_ok=True)
    m.touch()
    cli.end_session(root, sid, transcript)
    rec = session.record_of(Chain(Store(root).chain_path("session")), sid)
    return bool(rec and rec.end)


def _requests() -> list[Path]:
    d = ending_dir()
    return sorted(d.glob("*.json")) if d.is_dir() else []


def superseded(chain, rec) -> bool:
    """A NEWER session sealed on the same owner — `/clear` re-mints inside the same live process
    (`session.py`, *"many sessions per owner pid, and the greatest `start` wins"*).
    """
    from engram import session
    b = rec.binding
    if not b or not b.owner_pid:
        return False
    return any(s.id != rec.id and s.binding == b and (s.start or "") > (rec.start or "")
               for s in session.sessions_from(chain))


def _over(root, chain, rec) -> bool:
    from engram import session
    return session.is_over(root, rec) or superseded(chain, rec)


def resolve_ending(chain, host: str) -> str:
    """The session THIS host id opened — open or already closed — or `""`. Never the door, never the
    caller's ancestry. 🔑: the ONE resolver for every close — the drain's and `session-end`'s (legacy
    hook or by hand) — because the starting door's resume rule finds a successor by the CALLER's
    ancestry, and closed the live session it ran from.
    """
    from engram import device, session
    dev = device.device_id()
    return session.minted_for_alias(chain, dev, host) or session.ended_for_alias(chain, dev, host)


def session_for(chain, payload: dict, host: "str | None" = None) -> "tuple[str, str]":
    """`(host id, session)` for an ending: `host`, else the one the terminal's adapter reads off `payload`,
    resolved by `resolve_ending`. The ONE place a close turns a payload into a session — the drain's and
    `session-end`'s — so neither can reach the starting door.
    """
    from engram.advise import adapters as _adapters
    host = host or _adapters.get().host_session_id(payload)
    return host, (resolve_ending(chain, host) if host else "")


def drain(root: Path) -> dict:
    """Tear down every requested session that is over, then the backstop. Returns counts. Never raises past
    a request.
    """
    from engram import logs, session
    from engram.chain import Chain
    from engram.store import Store
    out = {"requests": 0, "closed": 0, "waiting": 0, "unknown": 0, "backstop": 0}
    chain = Chain(Store(root).chain_path("session"))
    for req in _requests():
        out["requests"] += 1
        try:
            payload = json.loads(req.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logs.swallowed("endings", f"reading the end request {req.name}", exc)
            continue
        host, sid = session_for(chain, payload)          # the terminal owns its wire format
        if not sid:
            out["unknown"] += 1
            req.unlink(missing_ok=True)                 # no session ever opened under this host id: nothing to close
            continue
        rec = session.record_of(chain, sid)
        if rec is None or rec.end:
            req.unlink(missing_ok=True)                 # already closed: a second request is a no-op
            continue
        if not _over(root, chain, rec) or _recently_attempted(sid):
            out["waiting"] += 1                          # resumed, still live, or its last teardown did not close
            continue
        try:
            if _tear_down(root, sid, payload.get("transcript_path") or None):
                out["closed"] += 1
                req.unlink(missing_ok=True)              # removed only once the session IS closed
        except Exception as exc:                         # noqa: BLE001 — one session may not stop the others
            logs.swallowed("endings", f"tearing down session {sid[:8]}", exc, advisory=False)
        chain = Chain(Store(root).chain_path("session"))
    # the BACKSTOP — over by evidence, never asked for
    for rec in session.sessions_from(chain):
        if out["backstop"] >= BACKSTOP_PER_DRAIN:
            break
        if rec.end or _recently_attempted(rec.id) or not _over(root, chain, rec):
            continue
        try:
            if _tear_down(root, rec.id, None):
                out["backstop"] += 1
        except Exception as exc:                         # noqa: BLE001
            logs.swallowed("endings", f"closing the over session {rec.id[:8]}", exc, advisory=False)
    return out


def faults(root: Path) -> list[str]:
    """6 — a request waiting past `ENDING_STALE_S`. One line, oldest first; empty when none."""
    now = time.time()
    stale = [p for p in _requests() if now - p.stat().st_mtime > ENDING_STALE_S]
    if not stale:
        return []
    oldest = max(now - p.stat().st_mtime for p in stale)
    return [f"{len(stale)} session-end request(s) waiting longer than {int(ENDING_STALE_S // 60)} min "
            f"(oldest {int(oldest // 60)} min) — the daemon has not closed them"]
