"""Change-driven sync — the trigger is the store moving, not the clock."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from engram import config
from engram.sync import engine


@dataclass
class State:
    """What the daemon remembers between checks. Deliberately in memory, not on disk."""
    last_fingerprint: str | None = None
    last_poll: float = field(default_factory=lambda: 0.0)
    last_sync: float | None = None
    last_error: str | None = None


def fingerprint(root: Path) -> str:
    """A cheap, honest summary of "has anything syncable changed?"."""
    import os

    h = hashlib.sha256()
    root = Path(root)
    for rel in engine.syncable_paths(root):
        st = os.stat(root / rel)
        h.update(f"{rel}\x1e{st.st_mtime_ns}\x1e{st.st_size}\x1f".encode())
    return h.hexdigest()


def sync_if_changed(root: Path, state: State, now: float | None = None) -> dict | None:
    """Push if the store moved since last time. `None` when there was nothing to do."""
    now = time.monotonic() if now is None else now
    cfg = config.load(root)
    if not cfg.sync_enabled or not getattr(cfg, "sync_transport", ""):
        return None                                    # no walk, no stat, no import
    if state.last_poll and now - state.last_poll < float(getattr(cfg, "sync_poll_interval", 5.0)):
        return None
    state.last_poll = now

    config.migrate_machine_local(root)

    # refuse to sync a store something ELSE is already replicating. Checked here rather than
    # only at the CLI because the daemon is the path that runs unattended — and this is precisely the
    # failure a user would never connect to their file manager.
    from engram.sync import guard
    conflict = guard.nested_sync_conflict(root)
    if conflict:
        state.last_error = conflict
        record_status(root, state)
        return {"pushed": 0, "error": conflict}

    fp = fingerprint(root)
    if fp == state.last_fingerprint:
        return None

    from engram.sync import transport
    try:
        tp = transport.from_uri(cfg.sync_transport)
        pushed = engine.push(root, tp)
    except Exception as exc:                           # a broken transport may not take the daemon down
        state.last_error = repr(exc)
        record_status(root, state)
        return {"pushed": 0, "error": repr(exc)}

    # The fingerprint advances only on SUCCESS, so a failed push is retried on the next check rather
    # than being marked done — the difference between "retry" and "silently skipped".
    state.last_fingerprint = fp
    state.last_sync = time.time()
    state.last_error = None
    record_status(root, state, fingerprint_at_sync=fp)
    return {"pushed": pushed, "error": None}


STATUS_DIR = ".sync"


def status_path(root: Path) -> Path:
    return Path(root) / STATUS_DIR / "status.json"


def record_status(root: Path, state: State, fingerprint_at_sync: str | None = None) -> None:
    """Persist the OBSERVATION. Never the decision state."""
    p = status_path(root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_text(json.dumps({"last_sync": state.last_sync, "last_error": state.last_error,
                                   "fingerprint": fingerprint_at_sync}), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass                       # observability must never break the thing it observes


def _read_status(root: Path) -> dict:
    """A corrupt or absent file degrades to 'nothing recorded'. An observability surface that can crash is
    worse than none: it fails exactly when someone is consulting it.
    """
    try:
        return json.loads(status_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def status(root: Path, daemon_running: bool | None = None) -> dict:
    """What is actually true about this store's sync, as distinct states rather than a boolean."""
    cfg = config.load(root)
    rec = _read_status(root)
    out = {"state": "ok", "last_sync": rec.get("last_sync"), "last_error": rec.get("last_error"),
           "pending": False, "transport": getattr(cfg, "sync_transport", "") or None, "summary": ""}

    if not cfg.sync_enabled:
        out["state"] = "disabled"
        out["summary"] = "sync is off (set `sync_enabled = true` to turn it on)"
        return out
    if not out["transport"]:
        out["state"] = "unconfigured"
        out["summary"] = "sync is on but no `sync_transport` is set — nothing is being synced"
        return out

    if rec.get("last_error"):
        out["state"] = "failing"
        out["summary"] = f"the last sync FAILED: {rec['last_error']}"
        return out
    if not rec.get("last_sync"):
        out["state"] = "never-synced"
        out["summary"] = "sync is configured but has never run"
        return out

    if daemon_running is False:
        out["state"] = "stalled"
        out["summary"] = ("the daemon is NOT RUNNING, so nothing is watching for changes — "
                          f"the last successful sync was {_ago(rec['last_sync'])}")
        return out

    out["pending"] = fingerprint(root) != rec.get("fingerprint_at_sync", _fp_at(root, rec))
    if out["pending"]:
        out["state"] = "pending"
        out["summary"] = f"there are changes not yet on the wire (last sync {_ago(rec['last_sync'])})"
        return out
    out["summary"] = f"ok — everything is on the wire (last sync {_ago(rec['last_sync'])})"
    return out


REFUSAL_MARKERS = ("read-only", "past_due", "storage limit")

REFUSAL_KINDS = ("past_due", "read_only", "suspended", "storage_limit", "payment_failed")


def refusal(root: Path) -> str:
    """The server's own words if it is REFUSING our writes, else `""`."""
    try:
        rec = status(root)
        err = (rec.get("last_error") or "").strip()
    except Exception as exc:  # noqa: BLE001 — observability must not break its subject
        from engram import logs as _logs
        _logs.swallowed("sync", "reading sync status for a refusal notice", exc)
        return ""
    local = err if err and any(m in err.lower() for m in REFUSAL_MARKERS) else ""
    local_at = int(rec.get("last_sync") or 0)

    enrolled = True
    try:
        from engram import config as _config
        enrolled = bool((getattr(_config.load(root), "account_id", "") or "").strip())
    except Exception as exc:  # noqa: BLE001 — a config read may not break the line it decorates
        from engram import logs as _logs
        _logs.swallowed("sync", "reading the account id for a refusal notice", exc)

    try:
        from engram.sync import notice_feed
        feed_at, feed_text, feed_kind = (
            notice_feed.last_observed(root) if enrolled else (0, "", ""))
    except Exception as exc:  # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("sync", "reading the notice feed", exc)
        feed_at, feed_text, feed_kind = 0, "", ""

    # 🚨 a notice is only a REFUSAL if its `kind` says so. This returned `feed_text` for ANY
    # notice while filtering `local` through `REFUSAL_MARKERS` two lines up: one function, two
    # standards of evidence, and the looser one won on the louder surface. `device_added` is news.
    if feed_text and feed_kind in REFUSAL_KINDS and feed_at >= local_at:
        return feed_text
    return local


def _fp_at(root: Path, rec: dict) -> str | None:
    """The fingerprint recorded at the last successful sync, if any."""
    return rec.get("fingerprint")


def _ago(ts: float | None) -> str:
    if not ts:
        return "never"
    d = max(0, int(time.time() - ts))
    if d < 60:
        return f"{d}s ago"
    if d < 3600:
        return f"{d // 60}m ago"
    return f"{d // 3600}h ago"
