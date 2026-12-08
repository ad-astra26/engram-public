"""THE SESSION-BOUNDARY SELF-DIAGNOSTIC — one line healthy, loud when not."""
from __future__ import annotations

from pathlib import Path

from engram.lanes import HEALTHY_STATES as _HEALTHY      # `running` is healthy too — the one home


def _service_refusal(root: Path) -> str:
    """RENDER the *"the service is refusing your writes"* banner, or `""`."""
    try:
        from engram.sync import auto as _auto, notice_feed as _nf
        err = _auto.refusal(root)
        # showing a notice HERE is what marks it shown here — the seen-set is per machine
        # so a repeat poll stays quiet on this box and the
        # same news still reaches the user's other machines.
        _nf.take(root)
    except Exception as exc:                    # noqa: BLE001 — never break the line we are decorating
        from engram import logs as _logs
        _logs.swallowed("diagnostic", "reading sync status for a refusal banner", exc)
        return ""
    if not err:
        return ""
    # The server's sentence, VERBATIM, plus the one action that resolves it. We do not paraphrase a
    # billing state: the account service knows the amount and the dates, and we do not.
    return (f"🚨 engram: THE SYNC SERVICE IS REFUSING WRITES — {err}\n"
            f"   your local store still works — only the upload is refused.  `engram sync-status`")


def model_lines(root: Path) -> list[str]:
    """What engram did or will do about its MODELS, one line each — shown beside the health line and NOT
    folded into it: a healthy health line is suppressed at the call site, and an adoption must still be
    said.
    """
    try:
        from engram import llm as _llm
        return [f"ℹ️ engram model: {n}" for n in _llm.model_notes(root)]
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("diagnostic", "reading model notes", exc)
        return []


def session_start_line(root: Path) -> str:
    return _health_line(root)


def _health_line(root: Path) -> str:
    """One line at SessionStart — healthy, or loud and specific."""
    try:
        from engram import config as _config, lanes as _lanes
        cfg = _config.load(root)
        blocks = _lanes.status(root, cfg)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("diagnostic", "deriving lane health", exc)
        return ""

    if (refusal := _service_refusal(root)):
        return refusal

    try:
        _model = _lanes._llm_health(root)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("diagnostic", "reading model health", exc)
        _model = {}
    if _model.get("reachable") == "failed":
        _why = _model.get("why") or "no detail recorded"
        if _model.get("gone"):
            return (f"⚠️ engram: the configured model is GONE — set another in `[llm]`: {_why}\n"
                    f"   no framing, threads or distillation until then.  `engram doctor`")
        return f"⚠️ engram: the model is FAILING — {_why}.  `engram doctor`"

    bad = {lane: b for lane, b in blocks.items() if b["state"] not in _HEALTHY}
    stalled = {lane: b for lane, b in bad.items() if b["state"] == "stalled"}

    if stalled:
        lane, blk = sorted(stalled.items())[0]
        work = blocks.get("work", {})
        backlog = work.get("backlog", 0)
        spent = work.get("tokens_spent_today")
        # WEDGED vs UNDER-PROVISIONED — the two diagnoses that need opposite actions.
        verdict = ("tokens unspent — the lane is wedged, not under-provisioned"
                   if not spent else "budget spent — the lane is under-provisioned")
        since = blk.get("last_completed") or "never"
        return (f"⚠️ engram: {lane.upper()} lane STALLED since {since} ({blk['missed']} missed cycles)\n"
                f"   backlog {backlog} · {verdict}.  `engram stats`")

    if bad:
        # `late` or `unknown` — real, but not an outage. Named, never rounded up to "ok".
        detail = " · ".join(f"{lane} {b['state']}" for lane, b in sorted(bad.items()))
        return f"⚠️ engram: lanes {detail} — not an outage, but not confirmed working either."

    pages, seal = _corpus_facts(root)
    backlog = blocks.get("work", {}).get("backlog", 0)
    return (f"🧠 engram ok · lanes fast/work/slow ok · backlog {backlog} · "
            f"{pages:,} engrams · last seal {seal}")


def session_end_line(root: Path, *, digest: str, events: int = 0, contexts_learned: int = 0,
                     failure: str = "") -> str:
    """One line at SessionEnd. `failure` makes it loud — and is why that matters."""
    if failure:
        return (f"⚠️ engram: {failure} (see ~/.engram/hooks.log) · session trace KEPT for retry")
    parts = [f"session captured ({events} events)", f"digest {digest}"]
    if contexts_learned:
        # 's K9 accretion number, printed every session so the answer accumulates on its own.
        parts.append(f"{contexts_learned} contexts learned")
    return "🧠 engram: " + " · ".join(parts)


def _corpus_facts(root: Path) -> tuple[int, str]:
    """`(pages, human age of the last seal)` — the two facts the healthy line carries as evidence."""
    try:
        from engram import stats as _stats
        from engram.chain import Chain
        from engram.store import Store
        store = Store(root)
        pages = len(list(store.pages_dir.glob("*.md"))) if store.pages_dir.exists() else 0
        events = Chain(store.log_path).events()
        last = next((e.ts for e in reversed(events) if e.kind == "verify"), None)
        return pages, (_stats._age(last) or "never")
    except Exception:      # silent-ok: reports outward as 'unknown', which no success can produce
        return 0, "unknown"


def mcp_stamp_path() -> Path:
    """Where the MCP server records that it ANSWERED a tool call. One home, two readers."""
    from engram import paths
    return paths.private_home() / "run" / "mcp-served"


def mcp_served() -> None:
    """Record that a tool call was answered. Called by `mcp_server.handle` — cheap, and never fatal."""
    try:
        p = mcp_stamp_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    except OSError:              # silent-ok: observability may never break the thing it observes
        pass


def mcp_served_age_s() -> float | None:
    """Seconds since the MCP server last answered a call, or `None` if it never has."""
    import time as _t
    try:
        return max(0.0, _t.time() - mcp_stamp_path().stat().st_mtime)
    except OSError:
        return None


def readiness_line(root: Path) -> str:
    """One line: is the DAEMON keeping up, is the SKILL the code we think it is, does MCP answer?"""
    from engram import doctor as _doctor
    parts, healthy = [], True
    try:
        state, detail = _doctor.daemon(root)
        healthy &= state == _doctor.OK
        parts.append(f"daemon {detail}" if state != _doctor.OK else f"daemon ok ({detail})")
    except Exception as exc:                       # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("diagnostic", "reading daemon readiness", exc)
        return ""
    try:
        state, detail = _doctor.plugin_install()
        healthy &= state == _doctor.OK
        parts.append(f"skill {detail}")
    except Exception as exc:                       # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("diagnostic", "reading skill readiness", exc)
        parts.append("skill NOT CONFIRMED (could not compare the install)")
        healthy = False

    age = mcp_served_age_s()
    if age is None:
        parts.append("mcp NOT CONFIRMED (no tool call served yet — it is proven by USE, not by "
                     "registration)")
        healthy = False
    else:
        parts.append(f"mcp answered {_ago_s(age)}")
    head = "🧠 engram ready" if healthy else "🧠 engram ⚠️"
    return head + " · " + " · ".join(parts)


def _ago_s(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s ago"
    if seconds < 5400:
        return f"{int(seconds // 60)}m ago"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


_HEALTHY_MARKS = ("engram ok ", "daemon ok", " ok ·")


def reads_healthy(line: str) -> bool:
    """Does this line say engram is FINE? Fails closed — an unclassifiable line is shown."""
    low = (line or "").lower()
    if any(bad in low for bad in ("❌", "⚠️", "wedged", "stalled", "late", "failed", "missing")):
        return False
    return any(mark in low for mark in _HEALTHY_MARKS)
