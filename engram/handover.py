"""A CAPTURE THAT RUNS OUT OF TIME HANDS ITS TURN OVER."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

#: Where the requests wait, under the private home (`paths.private_home_path`).
HANDOVER_DIRNAME = "run/handover"
#: A request still waiting this long is reported. The fast lane runs about once a minute.
HANDOVER_STALE_S = 600.0
#: The hook moments a capture records, and so the ones a request can be replayed for.
REPLAYABLE = ("UserPromptSubmit", "PostToolUse", "PreToolUse", "Stop", "SubagentStop")
#: The source key of a turn written from a hook's payload: `hook:<capture id>` (assistant turns carry the
#: transcript record's own id).
SRC_PREFIX = "hook:"


def handover_dir() -> Path:
    from engram import paths
    return paths.private_home_path() / HANDOVER_DIRNAME


def new_id() -> str:
    """The id of ONE capture: the name of its request, and the key its turn is known by."""
    return f"{time.time_ns()}-{os.getpid()}"


def src_of(cap: str) -> str:
    return f"{SRC_PREFIX}{cap}"


def write_request(root, hook: dict, *, cap: str, sid: str = "", host_session: str = "") -> "Path | None":
    """Hand one capture over: a temp name, then a rename, so the drain never reads half a request. Never
    raises — it runs where the capture has already failed once, inside a hook that may not break the
    session.
    """
    try:
        if (hook.get("hook_event_name") or "") not in REPLAYABLE:
            return None                                # nothing a replay could write
        from engram import paths, trace
        d = handover_dir()
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        kept = {k: v for k, v in hook.items() if not (host_session and v == host_session)}
        doc = {"store": str(Path(root).resolve()), "cap": cap, "sid": sid, "host_session": host_session,
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "hook": trace._scrub(kept)}
        p = d / f"{cap}.json"
        paths.atomic_write(p, json.dumps(doc, ensure_ascii=False), private=True)
        return p
    except Exception as exc:                           # noqa: BLE001 — the promise above
        from engram import logs
        logs.swallowed("handover", "handing a capture over to the daemon", exc, advisory=False)
        return None


def requests() -> "list[Path]":
    d = handover_dir()
    return sorted(d.glob("*.json")) if d.is_dir() else []


def waiting_calls(root) -> "set[str]":
    """The tool calls whose capture waits here for `root`'s store, by call id. The end-of-turn pass leaves
    these to the drain: the request holds the hook's own payload, which is more than the transcript's
    result. Reads only; a request nobody can read is the drain's to set aside and report.
    """
    store, out = Path(root).resolve(), set()
    for req in requests():
        try:
            doc = json.loads(req.read_text(encoding="utf-8"))
            if Path(doc["store"]).resolve() == store and doc["hook"].get("tool_use_id"):
                out.add(doc["hook"]["tool_use_id"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):   # silent-ok: the drain reads it next, logs it and sets it aside
            continue
    return out


def _of(root, req: Path) -> "dict | None":
    """The request, when it belongs to `root`'s store. One nobody can read is set aside under another name,
    logged once and kept for a person: left in the queue it would be read, and fail, every cycle.
    """
    try:
        doc = json.loads(req.read_text(encoding="utf-8"))
        store, hook, cap = Path(doc["store"]).resolve(), doc["hook"], doc["cap"]
        if not isinstance(hook, dict) or (hook.get("hook_event_name") or "") not in REPLAYABLE or not cap:
            raise ValueError("not a handed-over capture")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        from engram import logs
        logs.swallowed("handover", f"reading the handed-over capture {req.name} (set aside as .unreadable)", exc,
                       advisory=False)
        try:
            req.replace(req.with_suffix(".unreadable"))   # move-ok: an unreadable request set aside under another name, never rewritten
        except OSError:                                 # silent-ok: it stays, is logged again, and ages into the fault
            pass
        return None
    return doc if store == Path(root).resolve() else None


def _held(sid: str, hook: dict, cap: str) -> "bool | None":
    """Whether the session's record already holds this capture's turn; `None` when nothing identifies it
    (the end-of-turn capture, which is repeatable: it reads the transcript from a position).
    """
    from engram import trace
    event = hook.get("hook_event_name") or ""
    if event in ("Stop", "SubagentStop"):
        return None
    known = trace.recorded(sid)
    call = hook.get("tool_use_id") or ""
    if event != "UserPromptSubmit" and call:
        return call in known.tools
    return src_of(cap) in known.turns


def drain(root: Path) -> dict:
    """Write every handed-over capture of `root`'s store. Returns counts. One drain at a time; never raises
    past a request.
    """
    from engram import cli, endings, logs, paths, session, telemetry, trace
    from engram.chain import Chain, _try_lock, _unlock
    from engram.store import Store
    out = {"requests": 0, "written": 0, "already": 0, "dropped": 0, "waiting": 0}
    waiting = requests()
    if not waiting:
        return out
    with paths.open_private_append(handover_dir() / "drain.lock") as lf:
        if not _try_lock(lf):
            return out                                  # another drain holds the queue: it writes them
        try:
            for req in waiting:
                doc = _of(root, req)
                if doc is None:
                    continue
                out["requests"] += 1
                hook, cap = doc["hook"], doc["cap"]
                try:
                    chain = Chain(Store(root).chain_path("session"))
                    host = doc.get("host_session") or ""
                    sid = doc.get("sid") or (endings.session_for(chain, hook, host)[1] if host else "")
                    rec = session.record_of(chain, sid) if sid else None
                    if rec is None or rec.end:
                        # no session ever opened under this host id, or it is closed and its page rendered: a turn
                        # written now would start a record nothing reads. Counted, never silent.
                        telemetry.record_degraded(Store(root), cli.CAPTURE_DEGRADED_EVENT, session=sid if rec else "",
                                                  host_session=host,
                                                  why="handed-over-" + ("after-close" if rec else "no-session"))
                        out["dropped"] += 1
                        req.unlink(missing_ok=True)
                        continue
                    if _held(sid, hook, cap):
                        out["already"] += 1             # its own hook finished the write after giving up
                        req.unlink(missing_ok=True)
                        continue
                    cli._capture_one_turn(root, hook, trace, sid=sid, cap=cap, handed_over=doc.get("at") or "")
                    if _held(sid, hook, cap) is False:
                        out["waiting"] += 1             # the write did not land: it waits, and past the limit it is a fault
                        continue
                    out["written"] += 1
                    req.unlink(missing_ok=True)
                except Exception as exc:                # noqa: BLE001 — one request may not stop the others
                    logs.swallowed("handover", f"writing the handed-over capture {req.name}", exc, advisory=False)
        finally:
            _unlock(lf)
    return out


def faults(root: Path) -> "list[str]":
    """A handed-over capture of this store still waiting past `HANDOVER_STALE_S`. One line; empty when
    none.
    """
    now = time.time()
    stale = []
    for req in requests():
        try:
            age = now - req.stat().st_mtime
            mine = Path(json.loads(req.read_text(encoding="utf-8"))["store"]).resolve() == Path(root).resolve()
        except (OSError, ValueError, KeyError, TypeError):   # silent-ok: drained meanwhile, or unreadable — the drain sets that aside and logs it
            continue
        if mine and age > HANDOVER_STALE_S:
            stale.append(age)
    if not stale:
        return []
    return [f"{len(stale)} captured turn(s) handed to the daemon are waiting longer than {int(HANDOVER_STALE_S // 60)} min "
            f"(oldest {int(max(stale) // 60)} min) — the daemon has not written them"]
