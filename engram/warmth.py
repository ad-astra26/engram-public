"""Is the embedding model WARM enough to be worth asking? — (6c)."""
from __future__ import annotations

import json
import time
from pathlib import Path

#: How long a published warmth reading stays meaningful. Longer than the keepalive interval so a
#: single missed ping does not blind the hook, short enough that a box that got busy five minutes ago
#: is not still described as fast.
WARMTH_TTL_S = 120.0

ACTIVITY_WINDOW_S = 900.0

#: EMA weight for a new reading. Low enough that one slow tick does not condemn a healthy daemon,
#: high enough that a box which just got busy is reflected within a couple of pings.
_ALPHA = 0.4


def _dir(root: Path) -> Path:
    from engram.control import socket_path
    return socket_path(root).parent


def _warmth_path(root: Path) -> Path:
    from engram.control import socket_path
    return _dir(root) / (socket_path(root).stem + ".warmth.json")


def _activity_path(root: Path) -> Path:
    from engram.control import socket_path
    return _dir(root) / (socket_path(root).stem + ".activity")


def note_activity(root: Path) -> None:
    """The hook says "someone is working" — called even when the embed call is SKIPPED."""
    try:
        p = _activity_path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(time.time()))
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("warmth", "recording hook activity", exc)


def recently_active(root: Path, window: float = ACTIVITY_WINDOW_S) -> bool:
    """Should the daemon bother warming? False on an idle box — no wasted work, no wasted tokens."""
    try:
        return (time.time() - float(_activity_path(root).read_text().strip())) <= window
    except (OSError, ValueError):
        return False


def record(root: Path, latency_s: float) -> None:
    """The daemon publishes what its last ping actually cost (EMA-folded)."""
    try:
        p = _warmth_path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        prev = None
        try:
            prev = float(json.loads(p.read_text()).get("latency_s"))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        ema = latency_s if prev is None else (_ALPHA * latency_s + (1 - _ALPHA) * prev)
        p.write_text(json.dumps({"latency_s": round(ema, 4), "last_s": round(latency_s, 4),
                                 "at": time.time()}))
    except OSError:
        pass


def read(root: Path) -> tuple[float | None, float | None]:
    """`(ema_latency_s, age_s)` — or `(None, None)` when nothing usable has been published."""
    try:
        d = json.loads(_warmth_path(root).read_text())
        return float(d["latency_s"]), time.time() - float(d["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def worth_asking(root: Path, budget_s: float) -> tuple[bool, str]:
    """Should the hook spend its budget on a semantic call? Returns `(decision, why)`."""
    ema, age = read(root)
    if ema is None:
        return False, "lexical (warmth unknown — not asking)"
    if age is not None and age > WARMTH_TTL_S:
        return False, f"lexical (warmth stale {age:.0f}s — not asking)"
    if ema > budget_s:
        return False, f"lexical (daemon cold {ema * 1000:.0f}ms > {budget_s * 1000:.0f}ms budget)"
    return True, "embed"
