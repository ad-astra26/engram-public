"""EVERY FAULT OF EVERY SUBSYSTEM REACHES THE SESSIONS."""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

from engram.quality import Fault, TODO_REPORT, fault_from_doc

#: A published verdict older than this is not current — the daemon (or its fast lane) has stopped computing it.
STALE_S = 300.0
#: a fault gone for this long has CLEARED: coming back after it is a new presence (told again), coming back
#: before it is a flap (the same presence, silent); and staying gone this long is said once as "working again".
CLEAR_S = 30 * 60.0
#: how long the verdict remembers a fault that is gone. Past it, nothing is said about that fault's clearing.
HISTORY_KEEP_S = 24 * 3600.0
#: The notice's two first lines — constants, because proofs and the hook-record analysis find a notice by them
#: (a reworded message orphans the proof that looked for the old words).
NOT_WORKING = "🚨 engram — a subsystem is not working:"
#: 1 — how a LATER session card names the faults this session was already told. One constant, so a proof that
#: they are (or are not) named keys on the words the product really writes.
STILL_STANDING = "still not working"
DOCTOR_POINTER = "`engram doctor` shows each fault's evidence and what to do."
CARD_NAMED_OWN_WORDS = 150
WORKING_AGAIN = "✅ engram — working again"


def _dir() -> Path:
    from engram import paths
    return paths.private_home() / "health"


def _path(root: Path) -> Path:
    from engram import vault
    return _dir() / f"{vault.store_id(root)}.json"


def _corpus_path(root: Path) -> Path:
    return _path(root).with_suffix(".corpus.json")


def save_corpus(root: Path, faults: "list[Fault]") -> None:
    """The slow tick's corpus faults (`quality.faults`, which it already computes), stamped, for `verdict`
    to read.
    """
    from engram import paths
    try:
        _dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.atomic_write(_corpus_path(root), json.dumps(
            {"at": time.time(), "faults": [asdict(f) for f in faults]}), private=True)
    except Exception as exc:                            # noqa: BLE001 — a diagnostic may never kill the tick
        from engram import logs as _logs
        _logs.swallowed("health", "saving the corpus faults", exc, advisory=False)


def recall_path(root: Path) -> Path:
    """the slow lane's recall gauge, beside the verdict and the corpus faults, keyed by store identity."""
    return _path(root).with_suffix(".recall.json")


#: the window the recall gauge reports over, and how long samples are kept to fill it.
RECALL_WINDOW_S = 24 * 3600.0
_RECALL_KEEP_S = 48 * 3600.0


def _recall_samples(root: Path) -> list[dict]:
    doc = _load(recall_path(root)) or {}
    if "samples" in doc:
        return [x for x in doc["samples"] if isinstance(x, dict)]
    return [doc] if doc.get("at") else []                 # a single record reads as one sample


def save_recall(root: Path, score: dict, *, by: str) -> None:
    """APPEND one recall measurement (`oracle.score`'s counts), stamped WHEN and BY WHOM; samples older
    than 48 h go.
    """
    from engram import paths
    keep = {k: score.get(k) for k in ("asked", "answered", "rate", "skipped", "sample")}
    now = time.time()
    samples = [x for x in _recall_samples(root) if now - float(x.get("at") or 0) <= _RECALL_KEEP_S]
    samples.append({"at": now, "by": by, **keep})
    _dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.atomic_write(recall_path(root), json.dumps({"samples": samples}), private=True)


def read_recall(root: Path) -> dict | None:
    """The recall gauge over the last 24 h — `asked`/`answered` summed, `samples` counted, the NEWEST
    sample's `at`/`by` (so its age is what `doctor`'s stale rule reads). With nothing inside the window,
    the newest sample alone (it is then stale, and says so).
    """
    samples = sorted(_recall_samples(root), key=lambda x: float(x.get("at") or 0))
    if not samples:
        return None
    newest = samples[-1]
    window = [x for x in samples if float(newest["at"]) - float(x.get("at") or 0) <= RECALL_WINDOW_S
              and time.time() - float(x.get("at") or 0) <= RECALL_WINDOW_S] or [newest]
    asked = sum(int(x.get("asked") or 0) for x in window)
    answered = sum(int(x.get("answered") or 0) for x in window)
    return {**newest, "asked": asked, "answered": answered, "rate": (answered / asked) if asked else None,
            "samples": len(window)}


def paraphrases_path(root: Path) -> Path:
    """the daily paraphrase-set figure — the realistic case, stored beside the author-worded gauge."""
    return _path(root).with_suffix(".paraphrases.json")


def save_paraphrases(root: Path, score: dict) -> None:
    from engram import paths
    keep = {k: score.get(k) for k in ("asked", "answered", "rate", "present", "total", "none", "partial")}
    _dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.atomic_write(paraphrases_path(root), json.dumps({"at": time.time(), **keep}), private=True)


def read_paraphrases(root: Path) -> dict | None:
    return _load(paraphrases_path(root))


def _load(path: Path) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None                                     # silent-ok: absent IS the answer — the caller says so as a fault


#: what to do when the verdict was never computed, or stopped being computed: the fast cycle publishes it.
#: WHAT starts the worker is not said here: the `daemon` row reads it from the machine, and a
#: second sentence about it was true on some machines only (under `ENGRAM_PERSIST=off`, `engram init` starts nothing).
TODO_VERDICT = ("`engram lane-run fast` computes it now. It stays computed only while the background worker runs: the "
                "`daemon` row above says whether it runs"
                ", and what starts it on this machine"
                ".")


def _model_todo(root: Path, kind: str = "") -> str:
    """where a failing model's cause can be changed: every place the key is looked for, in the order
    `llm.provider_status` looks, and the settings that name the models. A call that was not sent because
    the operator's own function could not be asked has another remedy, chosen by the failure's KIND,
    never by its words.
    """
    from engram import llm as _llm
    if kind == _llm.BEFORE_CALL_KIND:
        return ("No call is sent while the function named in `llm_before_call` cannot be asked. Repair the file the row "
                "names, or take the setting out: `engram config-set llm_before_call \"\"`. The row clears on the first "
                "call that is answered.")
    places = ", then ".join(f"`{p}`" for p in _llm.provider_status(root)["looked_in"])
    return (f"The row says what the provider answered. The key is read from {places}; the models are `light` and "
            f"`heavy` under `[llm]` in that last file. The row clears on the first call that is answered.")


def _lane_todo(lane: str, state: str, why: str) -> str:
    """what to do about a lane that is not working, by what the lane itself reports (`lanes.derive_state`)."""
    from engram import lanes as _lanes
    if why == "ENOSPC":
        return "The disk is full: free space first (the `disk` row says how much is left). The lane resumes by itself."
    if why:
        return "Nothing is broken in the lane: the row says what holds it."
    if state == "late":
        return "Nothing to run yet: one cycle is late, which a busy machine explains. If it does not recover, this row says so."
    return (f"`engram {_lanes.by_hand(lane)}` runs one {lane} cycle here. If it completes, the lane works and the background "
            f"worker is what stopped: `engram init` sets it to start again. If it fails, its error is the cause.")


def verdict(root: Path) -> "list[Fault]":
    """Every subsystem's current fault — lanes, corpus, disk, model, MCP calls. ONE list: doctor reads it
    too.
    """
    from engram import config as _config, lanes as _lanes, logs as _logs
    out: list[Fault] = []
    try:
        for lane, blk in _lanes.status(root, _config.load(root)).items():
            state = blk.get("state")
            if state not in _lanes.HEALTHY_STATES:
                why = blk.get("fault") or ""
                out.append(Fault(f"lane-{lane}", 1, f"the {lane} lane is {state}" + (f": {why}" if why else ""),
                                 brief=f"the {lane} lane is {state}",
                                 todo=_lane_todo(lane, state, why)))
            elif blk.get("errors_24h"):
                # the evidence is the last failure in the cycle's own words — the count alone sent
                # a reader to the logs. The short line stays the count; nothing here can be run, so the row says so.
                last, at = blk.get("last_error"), blk.get("last_error_at")
                since = bool(at and blk.get("last_completed") and blk["last_completed"] > at)
                # What a session is TOLD says which it is: the lane has done the work since, or it has not.
                said = (f"{blk['errors_24h']} {lane} cycle(s) failed or were killed in 24 h — "
                        + ("the lane has completed since" if since else "that work did not happen"))
                todo = ("Nothing to run: " + ("the lane has completed since, and " if since else "")
                        + "this row clears 24 h after the last failure.")
                out.append(Fault(f"lane-{lane}-errors", int(blk["errors_24h"]),
                                 said + (f" · the last, {at}: {last}" if last else ""), brief=said, todo=todo))
        ended = _lanes.unclean_end()
        if ended:
            when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ended["noticed_at"])))
            flying = ", ".join(f"{lane}{where}" for lane, where in (ended.get("in_flight") or {}).items())
            short = "the engram service ended without being stopped (killed, crashed, or the machine went down)"
            out.append(Fault("service-ended-unclean", 1,
                             f"{short} — noticed {when}; in flight: {flying or 'no cycle'}", brief=short,
                             todo=("Nothing to run: the service is running again and its next cycles redo that work. "
                                   "The service manager's log says what ended it (with systemd: `journalctl --user -u "
                                   "engram.service`). This row clears 24 h after it was noticed.")))
    except Exception as exc:                            # noqa: BLE001 — one source failing is itself a fault
        _logs.swallowed("health", "reading the lanes", exc, advisory=False)
        out.append(Fault("lanes-unreadable", 1, f"lane health could not be read ({type(exc).__name__})",
                         brief="lane health could not be read",
                         todo=TODO_REPORT))
    try:
        from engram import units as _units
        out.extend(_units.faults(root))                  # engram's own systemd units
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading engram's systemd units", exc, advisory=False)
        out.append(Fault("units-unreadable", 1, f"engram's systemd units could not be read ({type(exc).__name__})",
                         brief="engram's systemd units could not be read",
                         todo=TODO_REPORT))
    try:
        from engram import site_check as _site
        if (sf := _site.fault(root)) is not None:
            out.append(sf)                               # the public site against the commit
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the site check", exc, advisory=False)
    corpus = _load(_corpus_path(root))
    for f in (corpus or {}).get("faults") or []:
        out.append(fault_from_doc(f))
    try:
        from engram import disk as _disk
        if (w := _disk.warning(root)):
            h = _disk.headroom(root)
            out.append(Fault("disk", 1, w, brief=f"{_disk.human(h['free'])} free on {h['mount']} — below the "
                                                 f"{_disk.human(h['floor'])} floor; writes are failing or about to",
                                           todo=f"Free space on the disk that holds the store (`{root}`) until more than "
                                                f"{_disk.human(h['floor'])} is free: the row then clears by itself. "
                                                f"`engram doctor disk` writes the steps by hand."))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the disk", exc, advisory=False)
    try:
        llm = _lanes._llm_health(root) or {}
        if llm.get("reachable") == "failed":
            _when = str(llm.get("checked") or "")[11:16] or "?"          # the evidence's age, said out loud
            out.append(Fault("model", 1, f"the model is failing (last checked {_when}): "
                                         f"{llm.get('why') or 'see `engram doctor`'}",
                             brief=f"the model is failing (last checked {_when})",
                             todo=_model_todo(root, str(llm.get("kind") or ""))))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the model's health", exc, advisory=False)
    try:
        from engram import doctor as _doctor
        status, short, msg, todo = _doctor.mcp_calls_said(root)
        if status != _doctor.OK:
            out.append(Fault("mcp-calls", 1, msg, brief=short, todo=todo))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the MCP calls", exc, advisory=False)
    try:
        from engram import handover as _handover                  # a handed-over capture left waiting
        for msg in _handover.faults(root):
            out.append(Fault("capture-handover", 1, msg, brief=msg,    # one line already
                             todo="`engram lane-run fast` runs the cycle that writes them and prints how many it wrote "
                                  "and how many still wait."))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the handed-over captures", exc, advisory=False)
    try:
        from engram import endings as _endings                    # 6: a session-end request left waiting
        for msg in _endings.faults(root):
            out.append(Fault("session-endings", 1, msg, brief=msg,     # one line already
                             todo="`engram lane-run fast` runs the cycle that closes them and prints how many it "
                                  "closed and how many still wait. One whose session is still open is right to wait."))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the session-end requests", exc, advisory=False)
    return out


def _history(prev: "dict | None", names: "set[str]", now: float) -> dict:
    """Each fault's CLOCK, carried from the last publish to this one ( 1): `since` — when its current
    presence began — and `absent_since` — the first publish that found it gone (`None` while it is
    present).
    """
    old = (prev or {}).get("history")
    first = not isinstance(old, dict)
    old = old if isinstance(old, dict) else {}
    out: dict = {}
    for name in names:
        h = old.get(name)
        if not isinstance(h, dict):
            out[name] = {"since": 0.0 if first else now, "absent_since": None}
        elif h.get("absent_since") is None:
            out[name] = {"since": float(h.get("since") or 0.0), "absent_since": None}        # standing
        elif now - float(h["absent_since"]) >= CLEAR_S:
            out[name] = {"since": now, "absent_since": None}                                 # back after a real clearing
        else:
            out[name] = {"since": float(h.get("since") or 0.0), "absent_since": None}        # a flap: the same presence
    for name, h in old.items():
        if name in names or not isinstance(h, dict):
            continue
        gone = float(h.get("absent_since") or now)
        if now - gone < HISTORY_KEEP_S:
            out[name] = {"since": float(h.get("since") or 0.0), "absent_since": gone}
    return out


def publish(root: Path) -> None:
    """Compute the verdict and write it where every hook reads it — the fast lane calls this each cycle."""
    from engram import paths
    try:
        faults = verdict(root)
        now = time.time()
        _dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        doc = {"at": now, "faults": [asdict(f) for f in faults],
               "history": _history(_load(_path(root)), {f.name for f in faults}, now)}
        paths.atomic_write(_path(root), json.dumps(doc), private=True)
    except Exception as exc:                            # noqa: BLE001 — the lane goes on; the STALE file then says so
        from engram import logs as _logs
        _logs.swallowed("health", "publishing the verdict", exc, advisory=False)


def read(root: Path) -> "list[Fault]":
    """The published verdict, as a hook may read it — never computed here. Absent or stale is a fault of
    its own.
    """
    doc = _load(_path(root))
    if doc is None:
        return [Fault("health-not-computed", 1, "Engram's background worker has not checked its health yet — it does "
                                                 "within a minute of running; `engram doctor` shows whether it is",
                      brief="engram's background worker has not checked its health yet",
                      todo=TODO_VERDICT)]
    faults = [fault_from_doc(f) for f in doc.get("faults") or []]
    age = time.time() - float(doc.get("at") or 0)
    if age > STALE_S:
        faults.insert(0, Fault("health-not-computed", 1, f"the health verdict is {age / 60:.0f} min old — the daemon "
                                                          f"has stopped computing it (`engram doctor`)",
                                 brief=f"the health verdict is {age / 60:.0f} min old — the daemon has stopped computing it",
                                 todo=TODO_VERDICT))
    return faults


def card_lines(root: Path, session_id: str = "") -> "list[str]":
    """The session-start card's FIRST lines: one for each current fault that is NEW to this session, then
    ONE line naming the faults the session was already told ( 1).
    """
    faults = read(root)
    shown, named = list(faults), []
    if session_id and faults:
        doc = _load(_path(root)) or {}
        history = doc.get("history") if isinstance(doc.get("history"), dict) else {}
        path = _seen_path(session_id)
        told, cleared, _known = _told(path)
        now = time.time()
        shown = []
        for f in faults:
            since = float((history.get(f.name) or {}).get("since") or 0.0)
            if f.name not in told or told[f.name] < since:
                shown.append(f)
                told[f.name] = now
            else:
                named.append(f)
        if shown:
            _remember(path, told, cleared)
    # 2 — a fault is shown by its SHORT line (`Fault.line`: the whole detail when it carries none); the detail
    # is `engram doctor`'s, and the pointer is owed exactly when a line says less than the detail.
    lines = [f"🚨 **ENGRAM FAULT · `{f.name}`** — {f.line}" for f in shown]
    if named:
        lines.append(f"🚨 **ENGRAM FAULT · {STILL_STANDING}** — " + ", ".join(f"`{f.name}`" for f in named)
                     + " (told earlier in this session)")
    if named or any(f.shortened for f in shown):
        lines.append(DOCTOR_POINTER)
    return lines


def notice(root: Path, session_id: str) -> str:
    """What THIS session has not been told — each fault ONCE, by itself (the mechanic of 1)."""
    doc = _load(_path(root)) or {}
    history = doc.get("history") if isinstance(doc.get("history"), dict) else {}
    faults = read(root)
    now = time.time()
    path = _seen_path(session_id)
    told, cleared, known = _told(path)
    before = (dict(told), dict(cleared))
    current = {f.name: f for f in faults}
    say = []
    for name, fault in current.items():
        since = float((history.get(name) or {}).get("since") or 0.0)
        if name not in told or told[name] < since:
            say.append(fault)
            told[name] = now
    again = []
    for name in sorted(set(told) - set(current)):
        gone = (history.get(name) or {}).get("absent_since")
        if gone is None:
            # No record of it going: a fault the READER raised (`health-not-computed` — nobody was publishing), or one
            # the verdict stopped remembering. Forgotten, so the next time it appears it is new ( 6).
            del told[name]
            cleared.pop(name, None)
        elif now - float(gone) >= CLEAR_S and cleared.get(name, 0.0) < told[name]:
            again.append(name)
            cleared[name] = now
    if not known or (told, cleared) != before:
        _remember(path, told, cleared)
    out: list[str] = []
    if say:
        standing = len(current) - len(say)
        out.append(NOT_WORKING)
        out += [f"  • `{f.name}` — {f.line}" for f in say]             # 2: the short line; `doctor` has the rest
        out.append("  (`engram doctor` for detail; each fault is told once"
                   + (f" — {standing} other(s) still standing, not repeated" if standing else "") + ".)")
    if again:
        out.append(f"{WORKING_AGAIN} (clear for 30 minutes or more): " + ", ".join(f"`{n}`" for n in again)
                   + ("." if current else ". Nothing else is reported."))
    return "\n".join(out)


def _seen_path(session_id: str) -> Path:
    return _dir() / "seen" / f"{session_id}.json"


def _told(path: Path) -> "tuple[dict[str, float], dict[str, float], bool]":
    """`(told, cleared, known)` — when this session was told each fault, when it was told each clearing,
    and whether it has a state file at all. A file of the shape before (`names`, one set) reads as "told
    all of these, then", so a live session is not told everything again by the upgrade.
    """
    prior = _load(path)
    if prior is None:
        return {}, {}, False
    if isinstance(prior.get("told"), dict):
        return ({str(k): float(v) for k, v in prior["told"].items()},
                {str(k): float(v) for k, v in (prior.get("cleared") or {}).items()}, True)
    at = float(prior.get("at") or 0.0)
    return {str(n): at for n in prior.get("names") or []}, {}, True


def _remember(path: Path, told: "dict[str, float]", cleared: "dict[str, float]") -> None:
    from engram import paths
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.atomic_write(path, json.dumps({"told": told, "cleared": cleared, "at": time.time()}), private=True)
    except Exception as exc:                            # noqa: BLE001 — a notice may never break a prompt
        from engram import logs as _logs
        _logs.swallowed("health", "remembering what a session was told", exc, advisory=True)
