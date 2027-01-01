"""THE WORK QUEUE — persisted, machine-local, ephemeral."""
from __future__ import annotations

import json
import time
from pathlib import Path

from engram import paths

FAILED_ASK, DELETION, DISPUTE, COMMAND_CANDIDATE, FRAME_CANDIDATE, \
    SESSION_TO_FRAME, FRAME_DISTIL, SESSION_CHECKPOINT = (
        "failed-ask", "deletion", "dispute", "command-candidate",
        "frame-candidate", "session-to-frame", "frame-distil", "session-checkpoint")
TYPES = (FAILED_ASK, DELETION, DISPUTE, COMMAND_CANDIDATE,
         FRAME_CANDIDATE, SESSION_TO_FRAME, FRAME_DISTIL, SESSION_CHECKPOINT)

#: Types with a WIRED producer today.
PRODUCERS = (FAILED_ASK, DISPUTE, COMMAND_CANDIDATE, FRAME_CANDIDATE, SESSION_TO_FRAME, FRAME_DISTIL,
             SESSION_CHECKPOINT)

UNBUILT: dict[str, str] = {
    DELETION: "the FIRST of the three daemon queues: a dangling "
              "`answers` edge is a "
              "CORRECTNESS defect, not an improvement: the store must not lie before it is made "
              "better. No producer exists yet, so a dangling edge is neither detected nor "
              "reconciled. It stays declared because the design asked for it and the gap is real; "
              "it is not a defect to be silenced.",
}

#: The three states, which are DIRECTORIES — the state of a record is where it is, so it is visible
#: on disk with `ls` and survives any crash. Claiming is by rename into `working/`.
RAW, READY, WORKING = "raw", "ready", "working"
STATES = (RAW, READY, WORKING)

NEEDS_TRACE_ENRICHMENT: dict[str, bool] = {
    FAILED_ASK: True,
    COMMAND_CANDIDATE: False,
    DISPUTE: False,
    DELETION: False,
    FRAME_CANDIDATE: False,
    SESSION_TO_FRAME: False,
    FRAME_DISTIL: False,       # reads the frame page it names; no trace
    SESSION_CHECKPOINT: False,  # renders from the trace as it STANDS — nothing to wait for
}

#: 🚨 EVERY type must state its answer HERE, not inherit one. The default exists to fail safe for a
#: type nobody declared, but silence is how `frame-candidate` acquired a wrong answer without anyone
#: choosing it. Asserted at import so a new type cannot ship undeclared.
assert set(NEEDS_TRACE_ENRICHMENT) == set(TYPES), (
    f"queue types missing a NEEDS_TRACE_ENRICHMENT declaration: "
    f"{sorted(set(TYPES) - set(NEEDS_TRACE_ENRICHMENT))} — declare it from what its CONSUMER reads")


NEEDS_PROJECT: dict[str, bool] = {
    COMMAND_CANDIDATE: True,
    FRAME_CANDIDATE: False,
    FRAME_DISTIL: False,       # the project travels in the subject, as frame-candidate's
    SESSION_TO_FRAME: False,
    SESSION_CHECKPOINT: False,  # the project travels in the subject, as session-to-frame's
    FAILED_ASK: False,
    DISPUTE: False,
    DELETION: False,
}

assert set(NEEDS_PROJECT) == set(TYPES), (
    f"queue types missing a NEEDS_PROJECT declaration: {sorted(set(TYPES) - set(NEEDS_PROJECT))} — "
    f"declare it from what its CONSUMER requires")


def needs_project(rtype: str) -> bool:
    """Must a record of this type carry a project to be drainable at all?"""
    return NEEDS_PROJECT.get(rtype, True)


def needs_enrichment(rtype: str) -> bool:
    """Does a record of this type have to wait in `raw/` for its trace?"""
    return NEEDS_TRACE_ENRICHMENT.get(rtype, True)


def initial_state(rtype: str) -> str:
    """Where a freshly-enqueued record of this type belongs. ONE rule, two callers (`enqueue` and the fast
    lane's sweep), so a record cannot be filed by one rule and promoted by another.
    """
    return RAW if needs_enrichment(rtype) else READY


def queue_dir(state: str = "") -> Path:
    d = paths.private_home() / "queue"
    return d / state if state else d


def _record_id(rtype: str, subject: dict) -> str:
    """`hash(type, subject)` — so one pending work item per (type, subject), not one per capture."""
    import json

    from engram.chain import content_hash
    canonical = json.dumps(subject, sort_keys=True, separators=(",", ":"), default=str)
    return content_hash(f"{rtype}\x1f{canonical}")[:16]


def path_for(rid: str, state: str = RAW) -> Path:
    return queue_dir(state) / f"{rid}.json"


def find(rid: str) -> tuple[Path, str] | None:
    """Where a record currently is. The state IS the directory, so this is the one place that knows."""
    for state in STATES:
        p = path_for(rid, state)
        if p.exists():
            return p, state
    return None


def enqueue(rtype: str, subject: dict, problem: str, before_context: str = "",
            after_context: str = "", scrub=None, project: str = "", session: str = "") -> str | None:
    """Drop a base record in `raw/`. Returns its id, or `None` if it was not written."""
    if rtype not in TYPES:
        raise ValueError(f"unknown queue record type {rtype!r}; known: {list(TYPES)}")
    if scrub is None:
        from engram.authoring import _scrub_context as scrub
    from engram.trace import _scrub as _deep
    problem = (scrub(problem) or "").strip()
    if not problem:
        return None                       # nothing to reason about is not a work item

    # 🔒 REFUSE WHAT CANNOT DRAIN, HERE — where the caller still knows why it has no project.
    # Writing it anyway does not defer the failure, it CONVERTS it: from a refusal the caller can act
    # on into 3 silent drain failures and a retirement that destroys the observation.
    if needs_project(rtype) and not (project or "").strip():
        from engram import logs as _logs
        _logs.swallowed("queue", f"enqueueing {rtype}",
                        ValueError(
                            f"refusing a {rtype} with no project: its consumer requires one, so this "
                            f"record could only fail every drain and be retired. The project is known "
                            f"HERE and unknowable at the drain — pass the project the work was "
                            f"observed in. Do NOT default it: guessing filed 28 pages under $HOME "
                            f"."),
                        advisory=True)
        return None

    rid = _record_id(rtype, subject)
    rec = {"id": rid, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "type": rtype, "subject": _deep(subject),
           "before_context": (scrub(before_context) or "") if before_context else "",
           "problem": problem,
           "project": project or "",
           # THE SESSION RIDES ON THE RECORD, for the same reason the project does: it is known where the
           # miss was observed, and without it the fast lane read EVERY trace on disk to find the one that holds the
           # prompt — 98 MB at a time, every 90 s. Empty means a producer that cannot say.
           "session": session or "",
           "after_context": (scrub(after_context) or "") if after_context else ""}
    # If it is already further along, do not drag it backwards to `raw/` — the corrector may have
    # enriched it, and re-capturing must not discard that work.
    existing = find(rid)
    target_state = existing[1] if existing else initial_state(rtype)
    if existing and existing[1] != RAW:
        rec = {**json.loads(existing[0].read_text(encoding="utf-8")), **{
            k: v for k, v in rec.items() if v}}
    return rid if _write(rec, target_state) else None


def sweep_promotable() -> int:
    """Promote every `raw/` record whose type needs no trace enrichment. Returns how many."""
    moved = 0
    for rec in pending(RAW):
        if needs_enrichment(rec.get("type", "")):
            continue
        if promote(rec["id"]):
            moved += 1
    return moved


def _write(rec: dict, state: str) -> bool:
    """temp + rename, so a reader never sees a half-written record. Never raises into a hook."""
    try:
        d = queue_dir(state)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        p = d / f"{rec['id']}.json"
        from engram.paths import atomic_write
        atomic_write(p, json.dumps(rec, ensure_ascii=False, indent=1), private=True)
        return True
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("queue", f"writing a {rec.get('type')} record", exc)
        return False


def read(rid: str) -> dict | None:
    hit = find(rid)
    if hit is None:
        return None
    try:
        return json.loads(hit[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def pending(state: str = RAW) -> list[dict]:
    """Every record in `state`. A corrupt file is skipped, never fatal — that is the point of one file per
    record: damage is bounded to the record it happened to.
    """
    out: list[dict] = []
    d = queue_dir(state)
    if not d.exists():
        return out
    for p in sorted(d.glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _move(rid: str, frm: str, to: str) -> bool:
    """Rename between states. **Atomic**, which is what makes claiming safe."""
    src = path_for(rid, frm)
    if not src.exists():
        return False
    try:
        dst = path_for(rid, to)
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        src.replace(dst)   # move-ok: a record changes state by moving between state directories
        return True
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("queue", f"moving {rid} {frm}->{to}", exc)
        return False


def promote(rid: str) -> bool:
    """`raw/ → ready/` — the corrector's move, once ambient context has been attached."""
    return _move(rid, RAW, READY)


def claim(rid: str) -> bool:
    """`ready/ → working/` — the drain's move."""
    if not _move(rid, READY, WORKING):
        return False
    rec = read(rid)
    if rec is not None:
        rec["claimed_at"] = time.time()
        _write(rec, WORKING)
    return True


def complete(root: Path, rid: str, by: str, result: str) -> bool:
    """Delete the bulk, keep the stamp."""
    rec = read(rid)
    if rec is None:
        return False
    subject = rec.get("subject") or {}
    if subject.get("kind") == "context" and subject.get("id"):
        from engram import context as _context
        _context.stamp_attempt(root, subject["id"], by=by, result=result)
    elif subject.get("kind") == "command" and subject.get("id"):
        from engram import commands as _commands
        _commands.record_refusal(root, subject["id"], result)
    hit = find(rid)
    if hit is not None:
        try:
            hit[0].unlink()
        except OSError:
            return False
    return True


DRAIN_MAX_ATTEMPTS = 3


def released_or_retired(root: Path, rid: str, reason: str,
                        max_attempts: int = DRAIN_MAX_ATTEMPTS, count: bool = True) -> str:
    """A drain produced NO result. Put the record somewhere it can make progress, or retire it."""
    rec = read(rid)
    if rec is None:
        return "retired"
    if not count:
        hit = find(rid)
        if hit is not None and hit[1] != READY:
            _move(rid, hit[1], READY)
        return "released"
    attempts = int(rec.get("attempts", 0)) + 1
    rec["attempts"] = attempts
    if attempts >= max_attempts:
        _write(rec, find(rid)[1] if find(rid) else WORKING)
        complete(root, rid, by="drain", result=f"no result after {attempts} attempts — {reason}")
        from engram import logs as _logs
        _logs.get("queue").info("retired %s after %d empty drains: %s", rid, attempts, reason)
        return "retired"
    hit = find(rid)
    if hit is not None:
        _write(rec, hit[1])
        if hit[1] != READY:
            _move(rid, hit[1], READY)
    return "released"


ENRICH_MAX_MISSES = 3


UNENRICHABLE_GRACE_H = 2.0


def _at_epoch(rec: dict) -> "float | None":
    """A record's `at` as epoch seconds, or `None` when undated. ONE parse for every age rule here."""
    try:
        return time.mktime(time.strptime(rec.get("at", ""), "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except (ValueError, TypeError):
        return None


def awaits_session_end(rec: dict, *, seen: set[str], now: "float | None" = None,
                       grace_h: float = UNENRICHABLE_GRACE_H) -> bool:
    """Is this record's ONLY legitimate mover a SESSION END — so no lane cadence may call it stuck?"""
    if not needs_enrichment(rec.get("type", "")):
        return False                       # swept every tick — the lane's cadence IS its clock
    if int(rec.get("enrich_misses", 0) or 0) >= ENRICH_MAX_MISSES:
        return False                       # retirement should already have taken; nothing else will
    problem = (rec.get("problem") or "").strip()
    if not problem or problem in seen:
        return True                        # its own session's trace is live — that session's end moves it
    at = _at_epoch(rec)
    if at is None:
        return False                       # `retire_unreachable` skips an undated record; it would sit forever
    return at > (now if now is not None else time.time()) - grace_h * 3600.0


def retire_unreachable(root: Path, seen: set[str], *, traces_read: int,
                       grace_h: float = UNENRICHABLE_GRACE_H) -> int:
    """Retire records whose prompt is in NO live trace — they can never be enriched."""
    if traces_read <= 0:
        return 0                           # see the docstring — never infer from an empty read
    cutoff = time.time() - grace_h * 3600.0
    retired = 0
    for rec in pending(RAW):
        if not needs_enrichment(rec.get("type", "")):
            continue
        problem = (rec.get("problem") or "").strip()
        if not problem or problem in seen:
            continue                       # still reachable — the corrector will get to it
        at = _at_epoch(rec)
        if at is None:
            continue                       # an undated record is not evidence of anything
        if at > cutoff:
            continue                       # inside the grace
        if complete(root, rec["id"], by="queue",
                    result="unreachable — its prompt is in no live trace, so no future cycle can "
                           "enrich it"):
            retired += 1
    if retired:
        from engram import logs as _logs
        _logs.get("queue").info(
            "retired %d record(s) whose trace is gone — they could never have been enriched", retired)
    return retired


def retire_unenrichable(root: Path, max_misses: int = ENRICH_MAX_MISSES) -> int:
    """Count one missed enrichment against every record still waiting, and retire those past the cap."""
    from engram import logs as _logs
    retired = 0
    for rec in pending(RAW):
        if not needs_enrichment(rec.get("type", "")):
            continue                       # it is not waiting on a trace; the sweep handles it
        step = "counting its missed enrichment"
        try:
            misses = int(rec.get("enrich_misses", 0)) + 1
            rec["enrich_misses"] = misses
            _write(rec, RAW)
            if misses < max_misses:
                continue
            step = f"retiring it at {misses} misses (stamp + unlink)"
            if complete(root, rec["id"], by="queue",
                        result=f"unenrichable — survived {misses} session ends; its trace is deleted"):
                retired += 1
        except Exception as exc:           # noqa: BLE001 — one record never aborts the rest
            _logs.swallowed("queue", f"{step} for record {rec.get('id')}", exc, advisory=False)
    if retired:
        _logs.get("queue").info("retired %d record(s) whose enrichment can never arrive", retired)
    return retired


# ── LIFETIMES ─────────────────────────────────────────────────────────────────────────────────────

def _age_hours(rec: dict) -> float:
    try:
        t = time.strptime(rec.get("at", ""), "%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, TypeError):
        return 0.0
    return max(0.0, (time.time() - time.mktime(t) + time.timezone) / 3600.0)


def expire(ttl_hours: float) -> int:
    """Drop records older than `ttl_hours`, in any state. Returns how many."""
    dropped = 0
    by_type: dict[str, int] = {}
    for state in STATES:
        for rec in pending(state):
            if _age_hours(rec) >= ttl_hours:
                try:
                    path_for(rec["id"], state).unlink()
                except OSError:
                    continue
                dropped += 1
                rtype = rec.get("type", "?")
                by_type[rtype] = by_type.get(rtype, 0) + 1
    if dropped:
        from engram import logs as _logs
        detail = ", ".join(f"{n} {t}" for t, n in sorted(by_type.items()))
        # INFO is the documented level for *"a thing happened that a curious operator would want"*,
        # and the root logger sits at INFO, so this reaches `~/.engram/engram.log` and the journal.
        _logs.get("queue").info("retired %d record(s) past %gh TTL: %s", dropped, ttl_hours, detail)
    return dropped


def reclaim(root: Path, timeout_minutes: float) -> int:
    """Hand back stalled `working/` records — to `ready/`, or to retirement. Returns how many."""
    back = 0
    now = time.time()
    for rec in pending(WORKING):
        claimed = rec.get("claimed_at")
        stale = claimed is None or (now - float(claimed)) >= timeout_minutes * 60.0
        if stale:
            released_or_retired(root, rec["id"],
                                reason=f"{rec.get('type')} abandoned — its worker died or was killed mid-drain")
            back += 1
    return back


def maintain(root: Path) -> dict:
    """The queue's CADENCE upkeep: age records out, and hand back claims nobody is working on."""
    from engram import config
    cfg = config.load(root)
    return {"expired": expire(cfg.queue_record_ttl_h),
            "reclaimed": reclaim(root, claim_timeout_minutes(cfg))}


def claim_timeout_minutes(cfg) -> float:
    """DERIVED from the lane that owns the drain — `work_interval x lane_stall_periods`."""
    # and NEVER SHORTER THAN THE CYCLE THAT HOLDS THE CLAIM. The derived value was 10 minutes against a
    # 15-minute ceiling, so a claim was handed back to `ready/` while its worker could still be alive. An abandoned
    # claim counts as an attempt, so that would also charge a live worker an attempt.
    from engram import lanes as _lanes
    derived = (getattr(cfg, "daemon_work_interval_s", 300) / 60.0) * getattr(cfg, "lane_stall_periods", 2)
    return max(derived, (_lanes.ceiling_s(_lanes.WORK) + 60.0) / 60.0)


def correct(session_id: str, *, window: int = 2, observed: "dict[str, tuple[str, str]] | None" = None) -> int:
    """Enrich every `raw/` record from this session's trace, then promote it. Returns how many."""
    records = pending(RAW)
    if not records:
        return 0
    # ONCE, for all of them — and the caller may hand us what it already observed, so the fast lane's two consumers
    # (this, and its "was this asked in any trace?") share one pass over the record.
    if observed is None:
        observed = observe(session_id, [rec.get("problem") or "" for rec in records], window=window)
    done = 0
    for rec in records:
        problem = (rec.get("problem") or "").strip()
        if problem not in observed:
            continue                          # nothing to observe yet — it stays in raw/ for next time
        before, after = observed[problem]
        rec["before_context"] = rec.get("before_context") or before
        rec["after_context"] = after
        if not rec["after_context"]:
            continue                          # the EFFECT has not happened yet; enriching now would
                                              # write the empty string over a future observation
        if _write(rec, RAW) and promote(rec["id"]):
            done += 1
    return done


AFTER_CONTEXT_SCAN_CAP = 8


#: What `_render` and `_renderable` read of an event: all that `observe` keeps of one.
_SHOWN = ("ask", "command", "path", "exit_code")


def observe(session_id: str, problems, *, window: int = 2) -> "dict[str, tuple[str, str]]":
    """`{problem: (before, after)}` for each of `problems` this session asked, in ONE pass over its record
    that holds `window` events before and `AFTER_CONTEXT_SCAN_CAP` after each. Not asked ⇒ not in the
    answer.
    """
    from collections import deque
    from engram import trace as _trace
    wanted = {p.strip() for p in problems if (p or "").strip()}
    recent: deque = deque(maxlen=window)
    found: dict[str, tuple[list[dict], list[dict]]] = {}
    for row in _trace.rows(session_id):
        payload = row.get("payload") or {}
        ev = {"event": row.get("event", "?"), "payload": {k: payload[k] for k in _SHOWN if k in payload}}
        for _before, after in found.values():
            if len(after) < AFTER_CONTEXT_SCAN_CAP:
                after.append(ev)
        ask = payload.get("ask") or ""
        for p in wanted:
            if ask and p in ask:
                found[p] = (list(recent), [])
        recent.append(ev)
    return {p: (_render(before), _after_context(after, -1, window)) for p, (before, after) in found.items()}


def _after_context(events: list[dict], idx: int, window: int) -> str:
    """The next `window` RENDERABLE events after `idx`, scanning at most `AFTER_CONTEXT_SCAN_CAP`."""
    picked: list[dict] = []
    for ev in events[idx + 1: idx + 1 + AFTER_CONTEXT_SCAN_CAP]:
        if _renderable(ev):
            picked.append(ev)
            if len(picked) == window:
                break
    return _render(picked)


def _renderable(ev: dict) -> bool:
    """Whether `_render` would emit anything for this event — ONE definition, two callers."""
    p = ev.get("payload") or {}
    return bool(p.get("ask") or p.get("command") or p.get("path"))


def _render(events: list[dict]) -> str:
    """A window of trace events as one scrubbed line. Already scrubbed on the way INTO the trace."""
    parts = []
    for ev in events:
        p = ev.get("payload") or {}
        what = p.get("ask") or p.get("command") or p.get("path") or ""
        if not what:            # `_renderable` above answers this same question for the scan
            continue
        code = p.get("exit_code")
        parts.append(f"{ev.get('event', '?')}: {what}" + (f" (exit {code})" if code is not None else ""))
    return " | ".join(parts)[:2000]
