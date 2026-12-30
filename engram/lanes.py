"""THE THREE LANES — one process, three cadences, per-lane liveness."""
from __future__ import annotations


from engram import portable as _portable
import json
import re
import time
from datetime import datetime
from pathlib import Path

FAST, WORK, SLOW = "fast", "work", "slow"
LANES = (FAST, WORK, SLOW)

#: A lane's own record of when it last FINISHED. Machine-local: it describes this box's daemon, not
#: the store's knowledge, so it never syncs: what describes one box stays on that box, and warmth is a fact
#: about this box.
STATE_FILE = "lane_state.json"


STATE_DIR = "lane_state"


def _state_dir() -> Path:
    from engram import paths
    return paths.private_home() / STATE_DIR


def _lane_path(lane: str) -> Path:
    return _state_dir() / f"{lane}.json"


def _legacy_state_path() -> Path:
    from engram import paths
    return paths.private_home() / STATE_FILE


def load_state() -> dict:
    """Every lane's stamp, merged. Reads the per-lane files; falls back to the legacy single file."""
    out: dict = {}
    try:
        legacy = json.loads(_legacy_state_path().read_text(encoding="utf-8"))
        if isinstance(legacy, dict):
            out.update({k: v for k, v in legacy.items() if isinstance(v, dict)})
    except (OSError, ValueError):
        pass
    for lane in LANES:
        try:
            entry = json.loads(_lane_path(lane).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue                      # absent, or being replaced this instant — the rename is atomic
        if isinstance(entry, dict):
            out[lane] = entry
    return out


def _backlog_key(backlog: int, backlog_ids: "list[str] | None") -> str:
    """What must CHANGE for the backlog to count as having moved."""
    if backlog_ids is None:
        return f"n:{backlog}"
    import hashlib
    joined = "\u0000".join(sorted(backlog_ids))
    return "h:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


WORKING_STATES = frozenset({"ok", "running"})
HEALTHY_STATES = WORKING_STATES | {"waiting"}


def _record_pid(lane: str, pid: int) -> None:
    """The running cycle's pid, written AFTER the spawn (the start stamp is written before it). A cycle
    that already finished has cleared `running_since`, and a pid without it is ignored by
    `reap_overdue`.
    """
    try:
        entry = _read_lane(lane)
        since = entry.get("running_since")
        if since:
            from engram import procs as _procs
            entry["running_pid"], entry["running_started"] = int(pid), _procs.started_at(int(pid))
            _write_lane(lane, entry)
    except Exception as exc:                          # a status stamp may never stop the cycle it describes
        from engram import logs as _logs
        _logs.swallowed("lanes", f"stamping the pid of a {lane} cycle", exc, advisory=True)


def record_draining(lane: str, what: str) -> None:
    """Stamp the record this cycle is draining NOW (`<type> <id8>`), so a kill names what it interrupted."""
    try:
        entry = _read_lane(lane)
        entry["running_record"] = what
        _write_lane(lane, entry)
    except Exception as exc:                          # a status stamp may never stop the cycle it describes
        from engram import logs as _logs
        _logs.swallowed("lanes", f"stamping the record a {lane} cycle drains", exc, advisory=True)


SUSPEND_GAP_S = 120.0
#: How often a long cycle's awake time is written to its lane file (the backstop's state survives a daemon restart).
AWAKE_SAVE_S = 30.0
_AWAKE: dict = {}


def awake_step(prev: float, now: float) -> float:
    """The running time between two checks — 0 for a gap only a suspended machine (or a clock set back)
    produces.
    """
    d = now - prev
    return d if 0 <= d <= SUSPEND_GAP_S else 0.0


def _awake_path(lane: str) -> Path:
    """The running cycle's awake time, in its OWN file, written ONLY by the daemon. It lived in the lane
    file, which the cycle's own process writes its completion into: two processes, one file — the race
    that one state file per lane had removed.
    """
    return _state_dir() / f"{lane}.awake.json"


def _read_awake(lane: str, entry: dict) -> "tuple[float, float]":
    """`(awake_s, checked_at)` saved for THIS cycle — matched by `(running_pid, running_since)`, so a file
    from an earlier cycle is never read as this one's. No match: nothing yet, and the cycle was last
    seen when it started.
    """
    since = float(entry["running_since"])
    try:
        doc = json.loads(_awake_path(lane).read_text(encoding="utf-8"))
        if doc.get("pid") == entry.get("running_pid") and float(doc.get("running_since")) == since:
            return float(doc["awake_s"]), float(doc["checked_at"])
    except (OSError, ValueError, KeyError, TypeError):
        pass                                          # silent-ok: no file, or another cycle's — the defaults are honest
    return 0.0, since


def _save_awake(lane: str, awake: float, now: float, entry: "dict | None" = None) -> None:
    """Write a running cycle's awake time and when it was last checked, at most every `AWAKE_SAVE_S` — to
    its own file.
    """
    try:
        entry = entry if entry is not None else _read_lane(lane)
        if not entry.get("running_since") or now - _read_awake(lane, entry)[1] < AWAKE_SAVE_S:
            return
        from engram import paths
        paths.atomic_write(_awake_path(lane), json.dumps({"pid": entry.get("running_pid"),
                                                          "running_since": float(entry["running_since"]),
                                                          "awake_s": awake, "checked_at": now}), private=True)
    except Exception as exc:                          # accounting may never stop the cycle it measures
        from engram import logs as _logs
        _logs.swallowed("lanes", f"saving the awake time of a {lane} cycle", exc, advisory=True)


#: A cycle in flight that nobody has checked for this long is UNWATCHED — its daemon is gone — and reads `stalled`
#: whatever its awake time says: a sleeping machine's daemon checks again within seconds of waking, a dead one never.
UNWATCHED_S = SUSPEND_GAP_S + AWAKE_SAVE_S


def awake_running_s(lane: str, entry: dict, now: float | None = None, *, save: bool = True) -> float:
    """How long the cycle in flight has run while the machine was AWAKE. Remembered per cycle in this
    process and saved every `AWAKE_SAVE_S` (to `<lane>.awake.json`); a cycle first seen by this process
    starts from what was saved. A READER (`derive_state`, for doctor) passes `save=False`: it computes
    and writes nothing.
    """
    now = time.time() if now is None else now
    since = float(entry["running_since"])
    key = (lane, entry.get("running_pid"), since)
    awake, last = _AWAKE.get(key) or _read_awake(lane, entry)
    awake += awake_step(last, now)
    if not save:
        return awake
    _AWAKE[key] = (awake, now)
    _save_awake(lane, awake, now, entry)
    return awake


def last_checked(lane: str, entry: dict) -> float:
    """When the daemon last checked the cycle in flight (its start, if never) — `derive_state`'s unwatched
    test.
    """
    return _read_awake(lane, entry)[1]


def _stage_path(lane: str) -> Path:
    """Where the cycle in flight says which stage it is in. Written ONLY by the cycle's own process."""
    return _state_dir() / f"{lane}.stage.json"


class Stages:
    """A cycle's named stages: `enter(name)` closes the stage before it and opens `name`; `close()` ends
    the last and returns every stage's milliseconds. Each boundary rewrites `<lane>.stage.json`, so a
    cycle KILLED mid-stage still says where it was. Keyed by `(pid, running_since)` — a later reader
    never quotes an earlier cycle's stage.
    """

    def __init__(self, lane: str, *, pid: "int | None" = None):
        import os
        self.lane, self.pid = lane, int(pid if pid is not None else os.getpid())
        self.since = _read_lane(lane).get("running_since")
        self.done: dict[str, int] = {}
        self.current: "str | None" = None
        self._t0 = 0.0
        self._at = 0.0
        self.mem: dict[str, dict] = {}
        self.steps: dict[str, dict] = {}
        self.step_now: "str | None" = None
        self._s0 = 0.0
        from engram import procs as _procs
        self.peak_mb: "int | None" = _procs.memory_mb()[1]     # the process's high-water mark at the last boundary
        self.peak_at: "str | None" = None                      # the stage, or `stage/step`, that last raised it

    @classmethod
    def resumed(cls, lane: str) -> "Stages | None":
        """The recorder for the REST of a cycle whose first stages this same process already closed — the slow
        cycle's once-a-day work, which begins after `daemon.tick` has closed its own. What was recorded
        stays: a kill there names its part AND the stages before it.
        """
        import os
        if _read_lane(lane).get("running_pid") != os.getpid():
            return None
        st = cls(lane)
        try:
            doc = json.loads(_stage_path(lane).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}                                  # silent-ok: nothing recorded before — it starts empty
        if doc.get("pid") == st.pid and doc.get("running_since") == st.since:
            st.done, st.mem, st.steps = dict(doc.get("done") or {}), dict(doc.get("mem") or {}), dict(doc.get("steps") or {})
        return st

    def enter(self, name: str) -> None:
        self._end()
        self.current, self._t0, self._at = name, time.perf_counter(), time.time()
        self._write()

    def close(self) -> dict[str, int]:
        self._end()
        self.current = None
        self._write()
        return dict(self.done)

    def step(self, name: str) -> None:
        """Open step `name` inside the current stage; outside a stage it is nothing."""
        if self.current is None:
            return
        self._boundary()
        self.step_now, self._s0 = name, time.perf_counter()
        self._write()

    def _boundary(self) -> None:
        """Read the process's memory and book it to the current stage, and to the step open in it."""
        from engram import procs as _procs
        now, peak = _procs.memory_mb()
        seen: dict[str, int] = {} if now is None else {"rss_mb": now}
        if peak is not None and peak > (self.peak_mb or 0):
            seen["peak_mb"] = self.peak_mb = peak              # the mark rose HERE: this stage and step raised it
            self.peak_at = f"{self.current}/{self.step_now}" if self.step_now else self.current
        self.mem.setdefault(self.current, {}).update(seen)
        if self.step_now is not None:
            entry = self.steps.setdefault(f"{self.current}/{self.step_now}", {"ms": 0})
            entry["ms"] += int((time.perf_counter() - self._s0) * 1000)
            entry.update(seen)

    def _end(self) -> None:
        if self.current is not None:
            self._boundary()
            self.step_now = None
            self.done[self.current] = self.done.get(self.current, 0) + int((time.perf_counter() - self._t0) * 1000)

    def _write(self) -> None:
        try:
            from engram import paths
            paths.atomic_write(_stage_path(self.lane), json.dumps({
                "pid": self.pid, "running_since": self.since, "stage": self.current, "stage_since": self._at,
                "done": self.done, "step": self.step_now, "mem": self.mem, "steps": self.steps}), private=True)
        except Exception as exc:                      # a stage record may never stop the cycle it describes
            from engram import logs as _logs
            _logs.swallowed("lanes", f"recording a {self.lane} cycle's stage", exc, advisory=True)


def _stage_note(lane: str, entry: dict, *, gone: bool = False) -> str:
    """` in stage X (N s in it; before it: a 1,200 s, b 300 s)` for the cycle `entry` describes — or `""`
    when its own process never recorded a stage (a record left by another cycle is never quoted).
    """
    try:
        doc = json.loads(_stage_path(lane).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""                                     # silent-ok: this cycle recorded no stage
    if doc.get("pid") != entry.get("running_pid") or doc.get("running_since") != entry.get("running_since") \
            or not doc.get("stage"):
        return ""
    before = ", ".join(f"{k} {v / 1000:,.0f} s" for k, v in sorted((doc.get("done") or {}).items(),
                                                                     key=lambda kv: -kv[1]))
    step = f", step {doc['step']}" if doc.get("step") else ""          # the step inside it, when it has one
    if gone:
        return (f" — last recorded in stage {doc['stage']}{step}, entered "
                f"{max(0.0, time.time() - float(doc.get('stage_since') or 0)):,.0f} s before this was noticed"
                + (f" (before it: {before})" if before else ""))
    return (f" in stage {doc['stage']}{step} ({max(0.0, time.time() - float(doc.get('stage_since') or 0)):,.0f} s in it"
            + (f"; before it: {before}" if before else "") + ")")


def record_start(lane: str, pid: int | None = None) -> None:
    """Stamp that a cycle of `lane` STARTED. `record_completion` clears it, a kill included — or
    `record_process_end`, when the cycle's process has more of the cycle's work to do after its stamp.
    """
    try:
        entry = (load_state().get(lane) or {}) if not _lane_path(lane).exists() else _read_lane(lane)
        entry["running_since"] = time.time()
        entry.pop("running_awake_s", None)             # awake time has its own file; drop an older version's
        entry.pop("running_checked_at", None)
        if pid:
            from engram import procs as _procs
            entry["running_pid"], entry["running_started"] = int(pid), _procs.started_at(int(pid))
        _write_lane(lane, entry)
    except Exception as exc:                          # a status stamp may never stop the cycle it describes
        from engram import logs as _logs
        _logs.swallowed("lanes", f"stamping the start of a {lane} cycle", exc, advisory=True)


def record_completion(lane: str, duration_ms: int, error: str = "", backlog: int | None = None,
                      backlog_ids: "list[str] | None" = None, skipped: str = "", still_running: bool = False,
                      held: bool = False) -> None:
    """Stamp that `lane` FINISHED a cycle. The stamp is the evidence `state` is derived from."""
    entry = (load_state().get(lane) or {}) if not _lane_path(lane).exists() else _read_lane(lane)
    now = time.time()
    if error or not still_running:
        entry.pop("running_since", None)               # the cycle in flight is over, however it ended
        entry.pop("running_pid", None)
        entry.pop("running_started", None)
    entry.pop("running_record", None)
    entry.pop("running_awake_s", None)
    entry.pop("running_checked_at", None)
    if backlog is not None:
        key = _backlog_key(backlog, backlog_ids)
        if entry.get("backlog_key", entry.get("backlog")) != key:
            entry["backlog_since"] = now
        entry["backlog"], entry["backlog_key"] = backlog, key
        entry.setdefault("backlog_since", now)
    if error:
        errs = [t for t in entry.get("errors", []) if now - t < 86400]
        errs.append(now)
        entry["errors"] = errs
        entry["last_error"] = error[:LAST_ERROR_MAX]
        # WHEN it failed, so `derive_state` can ask whether the lane is failing
        # NOW rather than whether it ever failed. Without this the alarm is immortal — one
        # ENOSPC would report a full disk forever, as a session whose end never fired read alive forever.
        entry["last_error_at"] = now
    else:
        entry["last_completed"] = now
        entry["last_duration_ms"] = duration_ms
        if skipped:
            entry["skipped"] = skipped                 # WHY this cycle moved nothing — the fault's words
        else:
            entry.pop("skipped", None)                 # a cycle that did its work clears it
        if skipped and held:
            entry["held"] = True                       # held by a limit, so waiting and not wedged
        else:
            entry.pop("held", None)
    try:
        _write_lane(lane, entry)
    except Exception as exc:
        # 🚨 ERROR, never advisory. A lane whose stamp cannot be
        # written looks STALLED FOREVER to `derive_state`, and the operator would be left to infer
        # a disk/permission fault from a health alarm about something else entirely.
        from engram import logs as _logs
        _logs.swallowed("lanes", f"recording {lane} completion", exc, advisory=False)


def record_process_end(lane: str, pid: int | None = None) -> None:
    """The process that ran this lane's cycle has finished ALL of the cycle. Ends the running mark that
    `record_completion(still_running=True)` left standing, and stamps nothing else: the completion is
    already on record.
    """
    import os
    try:
        entry = _read_lane(lane)
        if entry.get("running_pid") != int(os.getpid() if pid is None else pid):
            return
        for key in ("running_since", "running_pid", "running_started", "running_record"):
            entry.pop(key, None)
        _write_lane(lane, entry)
    except Exception as exc:
        # ERROR, never advisory: a mark left behind is closed by `reap_overdue` as a cycle that *"ended without
        # recording its completion"* — true of the mark, and this line is what says why.
        from engram import logs as _logs
        _logs.swallowed("lanes", f"ending the running mark of a {lane} cycle", exc, advisory=False)


def _read_lane(lane: str) -> dict:
    try:
        entry = json.loads(_lane_path(lane).read_text(encoding="utf-8"))
        return entry if isinstance(entry, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_lane(lane: str, entry: dict) -> None:
    """Replace this lane's file ATOMICALLY — a reader sees the old bytes or the new, never a mix."""
    from engram import paths
    d = _state_dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    # the one writer. This named its own `.{lane}.{pid}.tmp` and never removed it on a failure — 3,339 of them
    # sat in `lane_state/` on the live box, where no sweep looked.
    paths.atomic_write(_lane_path(lane), json.dumps(entry, indent=1), private=True)


def period_for(lane: str, cfg) -> float:
    return {FAST: float(getattr(cfg, "daemon_fast_interval_s", 60)),
            WORK: float(getattr(cfg, "daemon_work_interval_s", 300)),
            SLOW: float(getattr(cfg, "daemon_interval", 3600))}[lane]


def derive_state(lane: str, cfg, st: dict | None = None) -> dict:
    """One lane's live health. **Derived**, never stored: a view over what is there now, as a page's axes
    are.
    """
    st = load_state() if st is None else st
    entry = st.get(lane) or {}
    period = period_for(lane, cfg)
    last = entry.get("last_completed")
    now = time.time()
    stall_after = period * max(1, int(getattr(cfg, "lane_stall_periods", 2)))

    if not last:
        state, missed, age = "unknown", 0, None
    else:
        age = now - float(last)
        missed = int(age // period) if period else 0
        state = "ok" if age <= period else ("stalled" if age >= stall_after else "late")
        backlog, since = entry.get("backlog"), entry.get("backlog_since")
        if state == "ok" and backlog and since and (now - float(since)) >= stall_after:
            # held by a limit its operator set (the lane stamps it, `record_completion(held=True)`) is
            # WAITING: nothing is broken and no session is told. Anything else that moves nothing is wedged.
            state = "waiting" if entry.get("held") else "wedged"
    # A CYCLE IN FLIGHT IS `running`, not `late`. The timing states above ask only when a cycle last
    # FINISHED, so a lane inside one long cycle read `late` and then `stalled` — what a dead lane reads.
    # Bounded by the ceiling: a cycle older than its lane's `ceiling_s` was killed or hung, and reads `stalled`.
    running_s = None
    if entry.get("running_since"):
        running_s = round(awake_running_s(lane, entry, now, save=False), 1)   # awake time, read-only
        unwatched = now - last_checked(lane, entry) > UNWATCHED_S
        state = "running" if running_s < ceiling_s(lane) and not unwatched else "stalled"
    fault = None
    _err_at, _last = entry.get("last_error_at"), entry.get("last_completed")
    if _err_at and (not _last or float(_err_at) > float(_last)):
        from engram import disk as _disk
        if _disk.is_out_of_space(entry.get("last_error", "")):
            fault = "ENOSPC"
            state = "stalled"          # a lane that cannot write is not merely behind
    if fault is None and state not in WORKING_STATES and entry.get("skipped"):
        fault = entry["skipped"]       # a lane that cannot move its work says WHY
        if state == "waiting":         # and how much waits, the number that shows a limit set too low
            _n = int(entry.get("backlog") or 0)
            fault += f"; {_n} record{'s' if _n != 1 else ''} wait{'s' if _n == 1 else ''}"
    return {"state": state, "fault": fault,
            "last_completed": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last)) if last else None),
            "age_s": None if age is None else round(age, 1),
            "period_s": period,
            "missed": missed,
            "last_duration_ms": entry.get("last_duration_ms"),
            "running_s": running_s,
            "backlog_unmoved_s": (None if not entry.get("backlog_since")
                                  else round(now - float(entry["backlog_since"]), 1)),
            "errors_24h": len([t for t in entry.get("errors", []) if now - t < 86400]),
            # what the last failure SAID and when, for the row that counts them (`health.verdict`).
            "last_error": entry.get("last_error") or None,
            "last_error_at": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(_err_at))) if _err_at else None)}


def per_cycle_budget(cfg) -> int:
    """`llm_tokens_per_day x (work_interval_s / 86400)`."""
    per_day = int(getattr(cfg, "llm_tokens_per_day", 0))
    if per_day <= 0:
        return 0
    return max(1, int(per_day * (period_for(WORK, cfg) / 86400.0)))


def may_spend_tokens(root: Path, cfg) -> bool:
    """May the LLM lane spend right now? **Only the budget that measures spend decides**."""
    if per_cycle_budget(cfg) <= 0:
        return False
    try:
        from engram import spend as _spend
        if _spend.remaining(root, cfg) <= 0:
            return False
    except Exception:      # silent-ok: fails CLOSED — cannot read the ledger means do not spend
        return False
    from engram import llm as _llm
    if _llm.held(root, _llm.BACKGROUND):       # the operator's own function refused background work, and it stands
        return False
    return True


def status(root: Path, cfg) -> dict:
    """Every lane's block, for `daemon_status.json`, `engram stats` and the MCP tool — ONE derivation."""
    from engram import queue as _queue
    st = load_state()
    out = {lane: derive_state(lane, cfg, st) for lane in LANES}
    out[FAST]["backlog"] = len(_queue.pending(_queue.RAW))
    out[WORK]["backlog"] = len(_queue.pending(_queue.READY))
    out[WORK]["tokens_budget_per_day"] = int(getattr(cfg, "llm_tokens_per_day", 0))
    out[WORK]["tokens_budget_per_cycle"] = per_cycle_budget(cfg)
    out[WORK]["llm"] = _llm_health(root, cfg)
    return out


#: what `_llm_health` answers while the profile leaves the model off: not `unknown` (nothing is waiting to be
#: exercised) and never `failed` (no call can be made to clear a failure recorded before the profile was changed).
MODEL_OFF = "off"


def _llm_health(root: Path, cfg=None) -> dict:
    """LLM reachability, **checked LAZILY and never polled**."""
    if cfg is None:                                 # `status` hands over the settings it was given: one reading
        from engram import config as _config
        cfg = _config.load(root)
    if not cfg.enables("llm"):
        return {"reachable": MODEL_OFF, "checked": None, "why": f"the model layer is off: `profile` is `{cfg.profile}`"}
    why = "no call has been made yet"
    try:
        from engram import llm
        st = llm.last_call_status(root) if hasattr(llm, "last_call_status") else None
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("lanes", "reading last LLM call status", exc)
        st = None
        # ⚠️ Both branches answer `unknown`, but they are NOT the same fact and must not read as one.
        # "never called" is a healthy fresh install; "could not read the status" is a broken one, and
        # reporting the first when the second happened is the wrong value that reads as legitimate.
        why = f"could not read call status ({type(exc).__name__})"
    if not st:
        return {"reachable": "unknown", "checked": None, "why": why}

    from engram import llm as _llm
    recent = list(st.get("recent") or ([st.get("reachable")] if st.get("reachable") else []))
    tail = recent[-_llm.FAILURES_BEFORE_FAILED:]
    failed = (len(tail) >= _llm.FAILURES_BEFORE_FAILED
              and all(r == "failed" for r in tail))
    n_failed = sum(1 for r in recent if r == "failed")

    if st.get("reachable") == "failed" and st.get("transient") is False:
        out = dict(st)
        out["reachable"] = "failed"
        return out

    out = dict(st)
    out["reachable"] = "failed" if failed else "ok"
    if n_failed:
        # The COUNT, not just the verdict: it is what tells a reader whether they are looking at a
        # blip under load or an endpoint that is gone.
        out["why"] = (f"{n_failed} of the last {len(recent)} recent call(s) failed"
                      + (f" — latest: {st.get('why')}" if st.get("why") else ""))
    return out


def stalled(root: Path, cfg) -> list[str]:
    """Lanes that are `stalled` — what makes `engram stats` a CHECK rather than prose."""
    return [lane for lane, blk in status(root, cfg).items()
            if blk["state"] in ("stalled", "wedged")]


# ── THE CYCLES ────────────────────────────────────────────────────────────────────────────────────


def project_of_session(root, session_id: str) -> str:
    """The project a session belongs to, from the sealed session chain — `""` when unknown."""
    try:
        from engram.chain import Chain
        from engram.store import Store
        from engram import session as _session
        for s in _session.sessions_from(Chain(Store(root).chain_path("session"))):
            if s.id == session_id:
                return s.project or ""
    except Exception:                  # silent-ok: an unreadable chain is `doctor`'s store check
        return ""
    return ""


def fast_cycle(root: Path) -> dict:
    """Enrich every pending `raw/` record, GROUPED BY SESSION so each trace is read once."""
    from engram import queue as _queue, trace as _trace
    started = time.perf_counter()
    out = {"sessions": 0, "promoted": 0}
    try:
        out["swept"] = _queue.sweep_promotable()
        # 🔑 A CAPTURE THAT RAN OUT OF TIME HANDED ITS TURN OVER, and it is written here: BEFORE the closes
        # below, so a session's last turn is in its record when its page is rendered.
        try:
            from engram import handover as _handover
            out["handover"] = _handover.drain(root)
        except Exception as exc:                 # noqa: BLE001 — the rest of the cycle still runs
            from engram import logs as _logs
            _logs.swallowed("lanes", "writing the handed-over captures", exc, advisory=False)
        # 🔑 THE DAEMON CLOSES A SESSION: the SessionEnd hook only wrote a request (a terminal kills it at
        # ≈ 1.4–1.7 s); here every requested session that is OVER is torn down, plus the owner-death backstop.
        try:
            from engram import endings as _endings
            out["endings"] = _endings.drain(root)
        except Exception as exc:                 # noqa: BLE001 — the rest of the cycle still runs
            from engram import logs as _logs
            _logs.swallowed("lanes", "draining the session-end requests", exc, advisory=False)
        # what saves OWE (index, links, context) is done HERE, batched, never on the saver's turn.
        try:
            from engram import pending as _pending
            out["derived"] = _pending.drain(root)
        except Exception as exc:                 # noqa: BLE001 — the rest of the cycle still runs
            from engram import logs as _logs
            _logs.swallowed("lanes", "draining what saves owe", exc, advisory=False)
        # snapshot BEFORE the loop — the records whose reachability we are about to decide.
        _pending_asks = [r for r in _queue.pending(_queue.RAW)
                         if _queue.needs_enrichment(r.get("type", ""))]
        _seen: set[str] = set()
        _traces_read = 0
        d = _trace.trace_dir()
        sessions = sorted(p.stem for p in d.glob("*.jsonl")) if d.exists() else []
        from engram import commands as _commands
        out["mined"] = 0
        _needed = {r.get("session") for r in _pending_asks if r.get("session")}
        _legacy = any(not r.get("session") for r in _pending_asks)
        _traces_read += len(_needed - set(sessions))
        for sid in sessions:
            out["sessions"] += 1
            if not (_legacy or sid in _needed):
                events = None                      # nobody waits on this session: do not open it
            else:
                # 🔑 ONE read, TWO consumers. The grouping is load-bearing: 500 pending records for one
                # session must read that trace ONCE, not 500 times.
                events = _trace.read(sid)
                out["promoted"] += _queue.correct(sid, events=events)
                for _rec in _pending_asks:
                    _p = (_rec.get("problem") or "").strip()
                    if _p and _p not in _seen and _queue._index_of(events, _p) is not None:
                        _seen.add(_p)
                _traces_read += 1
            mine_traj = _commands.fold_outcomes(root, sid)
            if mine_traj is not None:
                # the project the lane ALREADY knows — see `project_of_session`
                _proj = project_of_session(root, sid)
                if not _proj:
                    out.setdefault("unattributed", []).append(sid[:8])
                else:
                    out["mined"] += _commands.mine_trajectories(root, mine_traj, project=_proj)
        _waiting = [r for r in _queue.pending(_queue.RAW) if not _queue.awaits_session_end(r, seen=_seen)]
        record_completion(FAST, int((time.perf_counter() - started) * 1000),
                          backlog=len(_waiting),
                          backlog_ids=[str(r.get("id", "")) for r in _waiting])
    except Exception as exc:
        record_completion(FAST, int((time.perf_counter() - started) * 1000), error=repr(exc))
        from engram import logs as _logs
        _logs.swallowed("lanes", "fast cycle", exc, advisory=False)
    else:
        out["retired_unreachable"] = _queue.retire_unreachable(
            root, _seen, traces_read=_traces_read)
    # the ONE health verdict, published every fast cycle for the hooks to read.
    from engram import health as _health
    _health.publish(root)
    return out


def _skip_reason(root: Path, cfg) -> str:
    """Why the work lane cannot spend, in words a reader can act on."""
    per_day = int(getattr(cfg, "llm_tokens_per_day", 0))
    if per_cycle_budget(cfg) <= 0:
        return "no token budget (`llm_tokens_per_day = 0`)"
    try:
        from engram import spend as _spend
        spent = per_day - int(_spend.remaining(root, cfg))
    except Exception as exc:                          # noqa: BLE001 — the reason may never stop the cycle
        from engram import logs as _logs
        _logs.swallowed("lanes", "reading today's spend for the skip reason", exc, advisory=True)
        return "the day's token budget is spent — it resumes when the day turns, or raise `llm_tokens_per_day`"
    if spent < per_day:
        from datetime import datetime
        from engram import llm as _llm
        hold = _llm.held(root, _llm.BACKGROUND)
        if hold:                                      # not the budget — the operator's own function said no
            return (f"the function in `llm_before_call` refused at {str(hold.get('since'))[11:16]}: "
                    f"{hold.get('reason')} — it is asked again at "
                    f"{datetime.fromtimestamp(float(hold['until'])).strftime('%H:%M')}")
    return (f"the day's token budget is spent ({spent:,} of {per_day:,}) — it resumes when the day turns, "
            f"or raise `llm_tokens_per_day`")


def _work_backlog(cfg) -> dict:
    """The `ready` records the work lane could move, stamped on EVERY completion (a skipped one included),
    so `derive_state` can see them NOT moving: `work_cycle` never passed it, `wedged` could never fire
    for this lane, and doctor printed `work=ok` over 17 days of skipped cycles. ⚖️ Only with a budget:
    `llm_tokens_per_day = 0` is a deliberate "spend nothing", and calling that wedged would cry wolf on
    a correct configuration.
    """
    if per_cycle_budget(cfg) <= 0:
        return {}
    try:
        from engram import queue as _queue
        ready = _queue.pending(_queue.READY)
    except Exception as exc:                          # noqa: BLE001 — a status stamp may never stop the cycle
        from engram import logs as _logs
        _logs.swallowed("lanes", "counting the work lane's backlog", exc, advisory=True)
        return {}
    return {"backlog": len(ready), "backlog_ids": [str(r.get("id", "")) for r in ready]}


def work_cycle(root: Path, cfg, drain=None, propose=None, llm_fn=None) -> dict:
    """Drain `ready/` in PRIORITY order until this cycle's token budget is spent, or it is empty."""
    started = time.perf_counter()
    # the cycle's DEADLINE, fixed once: past it no record is claimed and no model call is started
    # inside a framing job. `time.monotonic`, because a deadline must not move when the wall clock is set.
    deadline = time.monotonic() + WORK_CLAIM_DEADLINE_S
    out = {"claimed": 0, "completed": 0, "budget": per_cycle_budget(cfg), "spent": 0, "skipped": ""}
    try:
        from engram import queue as _queue
        try:
            from engram import arc as _arc_mod, projects as _projects_mod
            for _proj in _projects_mod.known(root):
                _touched = _arc_mod.backfill_derived_links(root, _proj)
                if _touched:
                    out["backfilled"] = out.get("backfilled", 0) + len(_touched)
        except Exception as exc:                      # noqa: BLE001
            from engram import logs as _logs
            _logs.swallowed("arc", "backfilling derived links onto older arcs", exc)

        if not may_spend_tokens(root, cfg):
            out["skipped"] = "no budget" if per_cycle_budget(cfg) <= 0 else "the day's budget is spent"
            record_completion(WORK, int((time.perf_counter() - started) * 1000), **_work_backlog(cfg),
                              skipped=_skip_reason(root, cfg), held=True)       # held by the budget
            return out
        for rec in _prioritised(root, _queue.pending(_queue.READY)):
            if out["spent"] >= out["budget"]:
                break
            if time.monotonic() >= deadline:           # a record claimed now could not finish
                out["deadline"] = True
                break
            if not _queue.claim(rec["id"]):
                continue
            out["claimed"] += 1
            record_draining(WORK, f"{rec.get('type')} {str(rec.get('id', ''))[:8]}")
            failure = ""
            _drain_started = datetime.now().isoformat(timespec="seconds")
            try:
                if drain is None:
                    from engram import miners as _miners
                    spent, result = _miners.drain(root, rec, propose=propose, llm_fn=llm_fn,
                                                  deadline=deadline)
                else:
                    spent, result = drain(root, rec)
            except Exception as exc:  # noqa: BLE001 — one record, not the lane
                spent, result, failure = 0, None, repr(exc)
                from engram import logs as _logs
                _is_outage = False
                from engram import llm as _llm_said
                if _llm_said.outage_since(root, _drain_started):
                    _is_outage = True
                _logs.swallowed("lanes", f"drain of {rec.get('type')} {rec.get('id', '')[:8]}",
                                exc, advisory=_is_outage)
            out["spent"] += int(spent or 0)
            if result and result.get("more"):
                # the job made progress and stopped at the deadline with work left. It YIELDS: back to
                # `ready/`, no attempt charged, and the next cycle continues it (what it judged is already saved).
                _queue.released_or_retired(root, rec["id"], reason=result.get("result", "yielded"), count=False)
                out["yielded"] = out.get("yielded", 0) + 1
            elif result:
                _queue.complete(root, rec["id"], by=result.get("by", "drain"),
                                result=result.get("result", "done"))
                out["completed"] += 1
            else:
                from engram import llm as _llm_outage
                _outage = _llm_outage.outage_since(root, _drain_started)
                what = _queue.released_or_retired(
                    root, rec["id"],
                    reason=f"{rec.get('type')} drain " + (f"raised {failure}" if failure
                                                          else "returned no result"),
                    count=not _outage)
                out[what] = out.get(what, 0) + 1

        # a cycle that RAN and ends held (its calls were refused, or it spent the day's last tokens) says so
        # like a cycle that was skipped. Otherwise the one cycle that asks again after each hold reads as a lane that
        # moves nothing for no reason, and sessions are told of a fault every quarter hour.
        _why = "" if may_spend_tokens(root, cfg) else _skip_reason(root, cfg)
        record_completion(WORK, int((time.perf_counter() - started) * 1000), **_work_backlog(cfg),
                          skipped=_why, held=bool(_why))
    except Exception as exc:
        record_completion(WORK, int((time.perf_counter() - started) * 1000), error=repr(exc))
        from engram import logs as _logs
        _logs.swallowed("lanes", "work cycle", exc, advisory=False)
    return out


def _prioritised(root: Path, records: list[dict]) -> list[dict]:
    """Most-repeated failure first: **priority, never a floor**."""
    from engram import context as _ctx
    nodes = {c.id: c for c in _ctx.all_contexts(root)}

    from engram import queue as _q
    _COST = {_q.DISPUTE: 0, _q.COMMAND_CANDIDATE: 1, _q.FAILED_ASK: 2,
             _q.SESSION_TO_FRAME: 3, _q.FRAME_CANDIDATE: 3, _q.FRAME_DISTIL: 3, _q.SESSION_CHECKPOINT: 3,
             _q.DELETION: 4}

    def weight(rec: dict) -> tuple:
        node = nodes.get((rec.get("subject") or {}).get("id", ""))
        repeats = len(node.interpretations) if node else 0
        attempts = len(node.attempts) if node else 0
        cost = _COST.get(rec.get("type"), 1)
        return (cost, -repeats, attempts, rec.get("at", ""))   # cheapest, most repeated, least tried
    return sorted(records, key=weight)


#: The child's per-lane verb. `slow` reuses the existing `tick`; the other two get one entrypoint each,
#: so the child is always a REAL product command a human can run by hand — never a private hook.
_CYCLE_VERB = {FAST: ("lane-run", FAST), WORK: ("lane-run", WORK), SLOW: ("tick", "--daily")}


def by_hand(lane: str) -> str:
    """What a person types after `engram` to run ONE cycle of this lane here: the lane's own verb, WITHOUT
    the once-a-day boundary — a slow lane that stopped a day ago would otherwise start a pass of hours
    in their terminal. Derived from `_CYCLE_VERB`, so a lane that changes its verb changes what its
    fault tells a reader to run.
    """
    return " ".join(word for word in _CYCLE_VERB[lane] if not word.startswith("--"))


def cycle_argv(lane: str, root) -> list[str]:
    """The exact command a fresh cycle runs. Split out so a test can assert the SHAPE without spawning."""
    import sys as _sys
    return [_sys.executable, "-m", "engram.cli", "--store", str(root), *_CYCLE_VERB[lane]]


CEILING_S = {FAST: 900.0, WORK: 10_800.0, SLOW: 10_800.0}

#: no record is CLAIMED after this many seconds of a work cycle, so a cycle still ends soon after; the value it
#: always had (`ceiling − CALL_RESERVE_S`). Its own constant: derived from a hang backstop it would grow to hours.
WORK_CLAIM_DEADLINE_S = 540.0


def ceiling_s(lane: str) -> float:
    return CEILING_S[lane]

CALL_RESERVE_S = 360.0


_CHILD_LEVEL = __import__("re").compile(r"\s(WARNING|ERROR|CRITICAL)\s")


def _forward_child_warnings(lane: str, err) -> None:
    """Re-log a lane child's WARNING / ERROR / CRITICAL lines through the daemon's logger."""
    if not err:
        return
    from engram import logs as _logs
    log = _logs.get("daemon")
    for line in (err.decode(errors="replace") if isinstance(err, bytes) else str(err)).splitlines():
        m = _CHILD_LEVEL.search(line)
        if m:
            log.log(getattr(__import__("logging"), m.group(1)), "%s cycle: %s", lane, line.strip())


def run_cycle_fresh(lane: str, root, stop=None) -> dict:
    """Run ONE cycle of `lane` in a fresh process. Returns `{pid, rc, error}`, or `{pid, detached}`."""
    import subprocess
    argv = cycle_argv(lane, root)
    record_start(lane)
    err_path = _state_dir() / f"{lane}.stderr"
    try:
        _state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(err_path, "wb") as err_fh:
            p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=err_fh)
    except OSError as exc:
        return {"pid": 0, "rc": -1, "error": f"could not spawn a fresh {lane} cycle: {exc}"}
    _record_pid(lane, p.pid)                           # so a cycle detached across a re-exec is still known
    awake, last = 0.0, time.time()                     # awake time only — a suspended machine is not a hang
    while True:
        try:
            p.wait(timeout=_CHILD_POLL_S)
            break
        except subprocess.TimeoutExpired:
            if stop is not None and stop.is_set():
                return {"pid": p.pid, "rc": None, "error": "", "detached": p.pid}
            now = time.time()
            awake, last = awake + awake_step(last, now), now
            _save_awake(lane, awake, now)              # readers tell a watched cycle from one nobody maintains
            if awake >= ceiling_s(lane):
                p.kill()
                p.wait()
                _forward_child_warnings(lane, _read_err(err_path))
                _entry = _read_lane(lane)
                what = _entry.get("running_record")                       # name what was interrupted
                return {"pid": p.pid, "rc": -1,
                        "error": f"{lane} cycle exceeded {ceiling_s(lane):.0f}s and was killed"
                                 + _stage_note(lane, _entry)              # and WHERE it was
                                 + (f" while draining {what}" if what else "")}
    err = _read_err(err_path)
    _forward_child_warnings(lane, err)                 # after EVERY cycle, not only a failed one
    if p.returncode != 0:
        said, where = what_failed(err)
        from engram import exits as _exits
        # 🔑 THE CYCLE'S OWN WORDS FIRST, the code's dictionary entry last. The entry for exit 1, 2 or 3 is
        # 201–203 characters and the lane record kept 200, so the record held none of what the cycle said.
        exited = f"exited {_exits.describe(p.returncode)}"
        if p.returncode < 0:                                   # killed by a signal — it said nothing itself
            exited += _stage_note(lane, _read_lane(lane), gone=True)
        return {"pid": p.pid, "rc": p.returncode,
                "error": (f"{lane} cycle failed: {said}{' — at ' + where if where else ''} · {exited}" if said
                          else f"{lane} cycle {exited}")}
    return {"pid": p.pid, "rc": 0, "error": ""}


#: How often a lane thread looks up from its running child — to notice a re-exec (`stop`) or a hang.
_CHILD_POLL_S = 5.0


#: how much of a failed cycle the lane record keeps, and how many of the engine's own stack lines.
LAST_ERROR_MAX = 600
WHERE_FRAMES = 3
_TRACEBACK = "Traceback (most recent call last)"
_TB_FRAME = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<fn>.+)$')


def _engine_file(path: str) -> str:
    """`advise/adapters.py` for a file INSIDE the engine's package, `""` for any other (the stdlib, a
    library, a script). Judged by the path the traceback printed, never by where THIS process loaded the
    engine from: a cycle runs the installed release, and the daemon that reads its output may be older
    code at another path.
    """
    parts = re.split(r"[\\/]", path)
    at = max((i for i, part in enumerate(parts[:-1]) if part == "engram"), default=None)
    if at is None or not all(part.isidentifier() for part in parts[at + 1:-1]):
        return ""                              # `.venv`, `python3.12`, `site-packages`: not a package of ours
    return "/".join(parts[at + 1:])


def what_failed(err: "bytes | str") -> "tuple[str, str]":
    """`(said, where)` — what a failed cycle said, and the engine's own lines it died in, innermost first."""
    text = err.decode(errors="replace") if isinstance(err, (bytes, bytearray)) else (err or "")
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        return "", ""
    start = max((i for i, ln in enumerate(lines) if ln.startswith(_TRACEBACK)), default=None)
    if start is None:
        return " / ".join(ln.strip() for ln in lines[-3:])[:300], ""
    frames = []
    for ln in lines[start + 1:]:
        m = _TB_FRAME.match(ln)
        if m and (inside := _engine_file(m["file"])):
            frames.append(f"{inside}:{m['line']} in {m['fn']}")
    return lines[-1].strip()[:300], " ← ".join(reversed(frames[-WHERE_FRAMES:]))


def _read_err(path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("lanes", f"reading a cycle's stderr ({path.name})", exc, advisory=True)
        return b""


def _cycle_running(entry: dict) -> bool:
    """Is the cycle this lane recorded still THAT process — `(pid, started)` through `procs`, the ONE
    answer: a recycled pid is never the cycle, and a zombie (a detached child its re-exec'd parent never
    waited on) is over.
    """
    pid = entry.get("running_pid")
    if not pid:
        return False
    from engram import procs as _procs
    started = entry.get("running_started")
    return _procs.still_running(int(pid), int(started)) if started is not None else _procs.pid_exists(int(pid))


def _collect(pid: int) -> None:
    """Reap a finished child of THIS process (a cycle detached by the re-exec that this process became), so
    it does not stay a zombie; a pid that is not our child is not ours to reap.
    """
    import os
    try:
        os.waitpid(int(pid), os.WNOHANG)
    except ChildProcessError:
        pass                                             # silent-ok: not our child — another process reaps it


def _service_path() -> Path:
    return _state_dir() / "service.json"


def _read_service() -> dict:
    try:
        doc = json.loads(_service_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}                                     # silent-ok: no service has recorded itself here yet
    return doc if isinstance(doc, dict) else {}


def _write_service(doc: dict) -> None:
    try:
        from engram import paths
        paths.atomic_write(_service_path(), json.dumps(doc), private=True)
    except Exception as exc:                          # a status record may never stop the daemon it describes
        from engram import logs as _logs
        _logs.swallowed("lanes", "recording the service's stop or start", exc, advisory=False)


def record_service_stop(pid: int, started: "int | None" = None) -> None:
    """The daemon is ending in an ORDERLY way — a stop signal, an asked-for exit, its run finished. Records
    who and when, and which cycles were ALIVE at this moment: only those were cut off by the stop.
    """
    alive: dict[str, list] = {}
    for lane in LANES:
        entry = _read_lane(lane) if _lane_path(lane).exists() else {}
        if entry.get("running_pid") and _cycle_running(entry):
            alive[lane] = [entry.get("running_pid"), entry.get("running_since")]
    doc = _read_service()
    doc["stop"] = {"at": time.time(), "pid": int(pid), "started": started, "alive": alive}
    _write_service(doc)


def _stopped_with_its_service(lane: str, entry: dict) -> bool:
    """Was THIS cycle alive when its service was asked to stop?"""
    alive = ((_read_service().get("stop") or {}).get("alive") or {}).get(lane)
    return bool(alive) and alive == [entry.get("running_pid"), entry.get("running_since")]


def record_interrupted(lane: str, why: str) -> None:
    """Close the mark of a cycle that did not fail: it was ended with its service. No error is counted; the
    next cycle does the work.
    """
    try:
        entry = _read_lane(lane)
        for key in ("running_since", "running_pid", "running_started", "running_record"):
            entry.pop(key, None)
        entry["last_interrupted"], entry["last_interrupted_at"] = why[:LAST_ERROR_MAX], time.time()
        _write_lane(lane, entry)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("lanes", f"recording that a {lane} cycle was interrupted", exc, advisory=False)


def record_service_start(pid: int, started: "int | None" = None) -> "dict | None":
    """A daemon takes the store. Returns what it found when the service BEFORE it ended without stopping —
    and records it, for the one fault that says so — or `None`.
    """
    doc = _read_service()
    mine = {"pid": int(pid), "started": started}
    before = doc.get("daemon")
    if before == mine:
        return None
    found = None
    stop = doc.get("stop") or {}
    if before and not (stop.get("pid") == before.get("pid") and stop.get("started") == before.get("started")):
        in_flight: dict[str, str] = {}
        for lane in LANES:
            entry = _read_lane(lane) if _lane_path(lane).exists() else {}
            if entry.get("running_pid") and not _cycle_running(entry):
                where = _stage_note(lane, entry, gone=True)
                in_flight[lane] = where
                record_interrupted(lane, f"the service ended without stopping while this {lane} cycle ran{where}")
        found = doc["unclean_end"] = {"noticed_at": time.time(), "in_flight": in_flight}
    doc["daemon"] = mine
    _write_service(doc)
    return found


def unclean_end(window_s: float = 86400.0) -> "dict | None":
    """The service's last end without a stop, while it is news (24 h) — for `health.verdict`."""
    found = _read_service().get("unclean_end")
    if not isinstance(found, dict) or time.time() - float(found.get("noticed_at") or 0) >= window_s:
        return None
    return found


def reap_overdue(lane: str) -> bool:
    """The hang backstop for a cycle no thread is waiting on (one detached across a re-exec). Past its
    lane's `ceiling_s` it is killed and recorded; a recorded cycle whose process is gone without
    recording is closed as an error. Returns whether it acted.
    """
    import os
    import signal
    entry = _read_lane(lane)
    pid, since = entry.get("running_pid"), entry.get("running_since")
    if not pid or not since:
        return False
    if not _cycle_running(entry):
        _collect(pid)
        if _stopped_with_its_service(lane, entry):         # asked to stop while it ran: interrupted, not failed
            record_interrupted(lane, f"{lane} cycle (pid {pid}) was stopped with the service"
                                     + _stage_note(lane, entry, gone=True))
            return False
        record_completion(lane, 0, error=f"{lane} cycle (pid {pid}) ended without recording its completion"
                                         + _stage_note(lane, entry, gone=True))    # and WHERE it was
        return True
    if awake_running_s(lane, entry) < ceiling_s(lane):     # awake time, never the night a laptop slept
        return False
    try:
        os.kill(int(pid), _portable.SIGKILL)
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("lanes", f"killing an overdue {lane} cycle (pid {pid})", exc, advisory=False)
    record_completion(lane, 0, error=f"{lane} cycle exceeded {ceiling_s(lane):.0f}s and was killed"
                                     + _stage_note(lane, entry))   # and WHERE it was
    return True

def is_due(lane: str, cfg) -> bool:
    """Is this lane DUE for a cycle? **Scheduling, never health**."""
    if _cycle_running(_read_lane(lane)):
        return False                   # a cycle is running (perhaps detached across a re-exec) — never two
    d = derive_state(lane, cfg)
    age, period = d.get("age_s"), d.get("period_s") or 0.0
    if age is None:
        return True                    # never ran: the deadlock a health check would create
    return period <= 0 or float(age) >= float(period)
