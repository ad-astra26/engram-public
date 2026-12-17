"""EVERY FAULT OF EVERY SUBSYSTEM REACHES THE SESSIONS."""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

from engram.quality import Fault

#: A published verdict older than this is not current — the daemon (or its fast lane) has stopped computing it.
STALE_S = 300.0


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
                out.append(Fault(f"lane-{lane}", 1, f"the {lane} lane is {state}" + (f": {why}" if why else "")))
            elif blk.get("errors_24h"):
                out.append(Fault(f"lane-{lane}-errors", int(blk["errors_24h"]),
                                 f"{blk['errors_24h']} {lane} cycle(s) failed or were killed in 24 h — that work did "
                                 f"not happen"))
    except Exception as exc:                            # noqa: BLE001 — one source failing is itself a fault
        _logs.swallowed("health", "reading the lanes", exc, advisory=False)
        out.append(Fault("lanes-unreadable", 1, f"lane health could not be read ({type(exc).__name__})"))
    try:
        from engram import units as _units
        out.extend(_units.faults(root))                  # engram's own systemd units
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading engram's systemd units", exc, advisory=False)
        out.append(Fault("units-unreadable", 1, f"engram's systemd units could not be read ({type(exc).__name__})"))
    try:
        from engram import site_check as _site
        if (sf := _site.fault(root)) is not None:
            out.append(sf)                               # the public site against the commit
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the site check", exc, advisory=False)
    corpus = _load(_corpus_path(root))
    for f in (corpus or {}).get("faults") or []:
        out.append(Fault(str(f.get("name")), int(f.get("count") or 0), str(f.get("detail") or "")))
    try:
        from engram import disk as _disk
        if (w := _disk.warning(root)):
            out.append(Fault("disk", 1, w))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the disk", exc, advisory=False)
    try:
        llm = _lanes._llm_health(root) or {}
        if llm.get("reachable") == "failed":
            _when = str(llm.get("checked") or "")[11:16] or "?"          # the evidence's age, said out loud
            out.append(Fault("model", 1, f"the model is failing (last checked {_when}): "
                                         f"{llm.get('why') or 'see `engram doctor`'}"))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the model's health", exc, advisory=False)
    try:
        from engram import doctor as _doctor
        status, msg = _doctor.mcp_calls(root)
        if status != _doctor.OK:
            out.append(Fault("mcp-calls", 1, msg))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the MCP calls", exc, advisory=False)
    try:
        from engram import endings as _endings                    # 6: a session-end request left waiting
        for msg in _endings.faults(root):
            out.append(Fault("session-endings", 1, msg))
    except Exception as exc:                            # noqa: BLE001
        _logs.swallowed("health", "reading the session-end requests", exc, advisory=False)
    return out


def publish(root: Path) -> None:
    """Compute the verdict and write it where every hook reads it — the fast lane calls this each cycle."""
    from engram import paths
    try:
        faults = verdict(root)
        _dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.atomic_write(_path(root), json.dumps({"at": time.time(), "faults": [asdict(f) for f in faults]}), private=True)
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
                                                 "within a minute of running; `engram doctor` shows whether it is")]
    faults = [Fault(str(f.get("name")), int(f.get("count") or 0), str(f.get("detail") or ""))
              for f in doc.get("faults") or []]
    age = time.time() - float(doc.get("at") or 0)
    if age > STALE_S:
        faults.insert(0, Fault("health-not-computed", 1, f"the health verdict is {age / 60:.0f} min old — the daemon "
                                                          f"has stopped computing it (`engram doctor`)"))
    return faults


def card_lines(root: Path) -> "list[str]":
    """The session-start card's FIRST lines: one per current fault, naming the subsystem and what is not
    happening.
    """
    return [f"🚨 **ENGRAM FAULT · `{f.name}`** — {f.detail}" for f in read(root)]


def notice(root: Path, session_id: str) -> str:
    """What THIS session has not yet been told: a fault set that differs from the one it last saw — once
    per change.
    """
    faults = read(root)
    key = sorted(f.name for f in faults)
    seen_path = _dir() / "seen" / f"{session_id}.json"
    prior = _load(seen_path)
    before = (prior or {}).get("names")
    if before == key or (prior is None and not key):
        if prior is None:
            _remember(seen_path, key)
        return ""
    _remember(seen_path, key)
    if not key:
        return f"✅ engram: every subsystem is working again (was: {', '.join(before or [])})."
    return ("🚨 engram — a subsystem is not working:\n"
            + "\n".join(f"  • `{f.name}` — {f.detail}" for f in faults)
            + "\n  (`engram doctor` for detail; you are told again only when this changes.)")


def _remember(path: Path, names: "list[str]") -> None:
    from engram import paths
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.atomic_write(path, json.dumps({"names": names, "at": time.time()}), private=True)
    except Exception as exc:                            # noqa: BLE001 — a notice may never break a prompt
        from engram import logs as _logs
        _logs.swallowed("health", "remembering what a session was told", exc, advisory=True)
