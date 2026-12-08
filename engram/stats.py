"""`engram stats` — the honest, live answer to *"is this thing actually doing anything for me?"*."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from engram import config


def _age(ts: str | None) -> str | None:
    """A timestamp as human elapsed time, or None. Freshness is the fact a user actually wants — an ISO
    string makes them do the subtraction, and they will not.
    """
    if not ts:
        return None
    try:
        delta = datetime.now() - datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    secs = int(delta.total_seconds())
    if secs < 0:
        return "just now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit} ago"
    return f"{secs}s ago"


def collect(root: Path) -> dict:
    """Every stat, as JSON-able data. The ONE derivation — the CLI, the MCP tool and the daemon op all call
    this rather than each computing its own view (a fact with two homes has a bug waiting).
    """
    try:
        from engram.store import Store as _Store
        _pages = list(_Store(root).pages())
    except Exception:                      # silent-ok: an unreadable store is `doctor`'s store check
        _pages = None
    try:
        from engram import quality as _quality
        _faults = _quality.faults(root, pages=_pages)
    except Exception:                      # silent-ok: a diagnostic may not break the report
        _faults = []
    import json

    from engram import chain as _chain
    with _chain.readonly():
        _data = _with_lanes(root, _collect(root, _pages))
        from dataclasses import asdict as _asdict
        _data["quality_faults"] = [_asdict(f) for f in _faults]
        return _data


def _with_lanes(root: Path, data: dict) -> dict:
    """Attach lane health from the ONE derivation `lanes.status`."""
    try:
        from engram import config as _config, lanes as _lanes
        cfg = _config.load(root)
        data["lanes"] = _lanes.status(root, cfg)
        data["lanes_stalled"] = _lanes.stalled(root, cfg)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("stats", "collecting lane health", exc)
    return data


def _service_refusal(root: Path) -> str:
    """The server's refusal message, or `""`. Degrades to `""` when sync is not installed at all."""
    try:
        from engram.sync import auto as _auto
        return _auto.refusal(root)
    except Exception as exc:  # noqa: BLE001 — a stat that cannot be read is not a crash
        from engram import logs as _logs
        _logs.swallowed("stats", "reading the sync refusal notice", exc)
        return ""


def _collect(root: Path, walked=None) -> dict:
    import json

    from engram import telemetry
    from engram.chain import Chain
    from engram.store import Store

    store = Store(root)
    summary = telemetry.summary(store)

    status_path = Path(root) / "daemon_status.json"
    status = {}
    if status_path.exists():
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
    last_tick = None
    if status_path.exists():
        last_tick = datetime.fromtimestamp(status_path.stat().st_mtime).isoformat()

    from engram import persist as _persist
    alive = _persist.daemon_alive(root)     # the ONE answer — this was an inline second copy of it

    events = Chain(store.log_path).events()
    digests = [e for e in events if e.kind in ("digest", "session-digest")]
    from datetime import date, timedelta
    week_ago = (date.today() - timedelta(days=7)).isoformat()

    # the disk, from the ONE gauge. Read-only, like everything here.
    from engram import disk as _disk
    try:
        _room = _disk.headroom(root)
    except Exception:                          # silent-ok: an unknown disk is reported as unknown, below
        _room = {"free": None, "floor": None, "ok": None, "mount": ""}

    return {
        "disk_free_bytes": _room["free"], "disk_floor_bytes": _room["floor"], "disk_ok": _room["ok"],

        "store": str(root),
        "pages": summary.get("pages_now"),
        "daemon_alive": alive,
        "daemon_last_tick": last_tick,
        "daemon_last_tick_age": _age(last_tick),
        # is the "do it now" API reachable? Reported explicitly, because an accelerator that is
        # quietly absent is indistinguishable from one that is present and idle — and its one known
        # failure (an over-long AF_UNIX path) is triggered by where the USER put their store.
        "control_api": _control(root),
        # ── what it saved you, net of what it cost you ────────────────────────────────────────────
        "recalls": summary.get("recalls"),
        "recall_saved_pct": summary.get("recall_saved_pct"),
        "tokens_saved_recall": summary.get("est_tokens_saved_recall"),
        "tokens_cost_autosearch": summary.get("est_tokens_injected_autosearch"),
        "tokens_cost_llm": summary.get("est_llm_tokens_spent"),
        "tokens_net": summary.get("est_tokens_net_of_llm"),
        # the ONE window the four token figures above are over, printed beside the NET.
        "tokens_window_from": summary.get("net_window_from"),
        "tokens_window_to": summary.get("net_window_to"),
        "tokens_window_hours": summary.get("net_window_hours"),
        "tokens_window_recalls": summary.get("net_window_recalls"),
        # ── what it captured ──────────────────────────────────────────────────────────────────────
        "sessions_digested": len(digests),
        "sessions_digested_this_week": sum(1 for e in digests if e.ts >= week_ago),
        "queued_digests": len(_queued(store)),
        # a faculty whose oracle cannot run on this terminal SAYS SO here. Collected
        # in `collect` so the CLI, the MCP tool and the daemon op all see the same answer — a
        # surface deriving this for itself is a second opinion about whether a faculty is alive.
        "oracles": _oracles(root),
        # ── the lesson nudge ( clause 6) ──────────────────────────────────────────────────
        "lessons_offered": summary.get("lessons_offered"),
        "lessons_linked": summary.get("lessons_linked"),
        "lessons_saved_after_offer": summary.get("lessons_saved_after_offer"),
        # ── the advisor ('s denominator) ────────────────────────────────────────────────────
        "advisor_offers": summary.get("advisor_offers"),
        "advisor_silences": summary.get("advisor_silences"),
        "advisor_invocations": summary.get("advisor_invocations"),
        "advisor_considered": summary.get("advisor_considered"),
        "advisor_offer_rate": summary.get("advisor_offer_rate"),
        "advisor_silence_reasons": summary.get("advisor_silence_reasons"),
        "advisor_reason_last": summary.get("advisor_reason_last"),
        "advisor_since": summary.get("advisor_since"),
        # offered -> pulled (OBSERVED) -> used (DECLARED). Kept as three numbers on purpose.
        "advisor_offered": summary.get("advisor_offered"),
        "advisor_attributed": summary.get("advisor_attributed"),
        "advisor_co_occurring": summary.get("advisor_co_occurring"),
        # offer/cite pairs the clock cannot order. Carried so the count has ONE home — a
        # number rendered from a dict nobody stores is a number nobody can check later.
        "advisor_unorderable": summary.get("advisor_unorderable"),
        "advisor_used_declared": summary.get("advisor_used_declared"),
        "sync_enabled": bool(getattr(config.load(root), "sync_enabled", False)),
        # the server's own words if it is refusing our writes, else "". Collected here so the
        # CLI, the MCP tool and the daemon op all see it — `collect` is the ONE derivation, and a
        # surface that computed this for itself is a second opinion about a billing state.
        "service_refusal": _service_refusal(root),
        "chain_ok": status.get("chain_ok"),
        "anchor_ok": status.get("anchor_ok"),
        "perms_ok": status.get("perms_ok"),
        "lint_defects": status.get("lint_defects"),
        "lint_advisories": status.get("lint_advisories"),
        **_spend_and_frames(root, walked),
    }


def _spend_and_frames(root: Path, walked=None) -> dict:
    """"""
    out = {"spend_in": 0, "spend_out": 0, "spend_today": 0, "spend_30d": 0,
           "spend_budget_note": "", "spend_usd_note": "", "spend_30d_usd": "",
           "spend_by_op": "", "frames": 0, "frame_candidates": 0, "open_anchors": 0,
           "threads": 0, "queue_note": "empty"}
    try:
        from engram import config, spend as _spend
        cfg = config.load(root)
        sp = _spend.today_split(root)
        out["spend_in"], out["spend_out"] = sp["in"], sp["out"]
        out["spend_today"] = sp["in"] + sp["out"]
        budget = int(getattr(cfg, "llm_tokens_per_day", 0) or 0)
        if budget > 0:
            out["spend_budget_note"] = (f"   of {budget:,}/day "
                                        f"({100 * out['spend_today'] // budget}%)")
        else:
            out["spend_budget_note"] = "   (budget 0 — the LLM lane is OFF)"
        m = _spend.month_totals(root)
        out["spend_30d"] = m["in"] + m["out"]
        usd = _spend.usd(root, cfg=cfg)
        if usd is None:
            # 🚨 Absence IS the answer. The provider publishes no prices — no field, no endpoint —
            # so a built-in rate would be a fabrication that reads as authoritative and goes wrong
            # the day a plan changes. Say what is missing and how to supply it.
            out["spend_usd_note"] = ("   · USD unknown: set `llm_price_in_per_mtok` and "
                                     "`llm_price_out_per_mtok` (providers quote $ per Mtok)")
        else:
            out["spend_usd_note"] = f"   ~ ${usd:,.2f}"
            mu = (m["in"] / 1e6 * float(cfg.llm_price_in_per_mtok)
                  + m["out"] / 1e6 * float(cfg.llm_price_out_per_mtok))
            out["spend_30d_usd"] = f"  ~ ${mu:,.2f}"
        out["spend_by_op"] = _spend_by_op(root)
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("stats", "collecting spend", exc, advisory=True)
    try:
        from collections import Counter
        from engram import queue as _queue, threads as _threads
        from engram.store import Store
        st = Store(root)
        pages = walked if walked is not None else list(st.pages())
        kinds = Counter(pg.kind for pg in pages)
        out["frames"], out["threads"] = kinds.get("session-frame", 0), kinds.get("thread", 0)
        projects = {pr for pg in pages for pr in (pg.projects or [])}
        out["open_anchors"] = sum(len(_threads.open_frames(st, pr)) for pr in projects)
        pend = Counter(r.get("type") for r in _queue.pending(_queue.READY))
        # a session frame awaiting its engram is `frame-distil`; a thread awaiting its engram is `frame-candidate`
        out["frame_candidates"] = pend.get(_queue.FRAME_CANDIDATE, 0) + pend.get(_queue.FRAME_DISTIL, 0)
        out["queue_note"] = " · ".join(f"{n} {t}" for t, n in pend.most_common()) or "empty"
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("stats", "collecting the frame layer", exc, advisory=True)
    return out


def _spend_by_op(root: Path) -> str:
    """Where today's tokens went."""
    from collections import Counter
    from datetime import datetime
    from engram import telemetry as _tel
    from engram.store import Store
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    day = midnight.isoformat()
    tok: Counter = Counter()
    try:
        for r in _tel.read_history(Store(root), having=('"llm"',), since=midnight):
            if r.get("event") == "llm" and str(r.get("ts", "")) >= day:
                tok[r.get("op") or "?"] += int(r.get("tokens") or 0)
    except Exception:      # silent-ok: attribution is a nicety; the spend total above is not
        return ""
    if not tok:
        return "by op: (nothing recorded today)"
    return "by op: " + " · ".join(f"{op} {n:,}" for op, n in tok.most_common(5))


def _oracles(root: Path) -> dict:
    """Which evidence-gathering faculties can actually RUN here."""
    from engram.advise import adapters
    a = adapters.get()
    available = a.supplies_command_outcomes()
    return {"command_mining": {
        "terminal": a.name,
        "available": available,
        # The reason is the adapter's to give, and it names the CAPABILITY — never "0 candidates".
        "unavailable_reason": "" if available else
                              f"no terminal adapter can supply command outcomes ({a.name})"}}


def _control(root: Path) -> dict:
    from engram import control
    reason = control.unavailable_reason(root)
    # `is_listening` CONNECTS; it does not test for the file. A SIGTERMed daemon leaves the socket
    # behind, so existence would report a healthy API for a dead process (see control.is_listening).
    return {"socket": str(control.socket_path(root)),
            "listening": False if reason else control.is_listening(root),
            "unavailable_reason": reason}


def _queued(store) -> list:
    from engram.digest import queued_digests
    try:
        return queued_digests(store)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("stats", "queued", exc, advisory=True)
        return []


def _mining(oracles: dict | None) -> str:
    """One line for the command-mining oracle — and it says UNAVAILABLE rather than nothing."""
    m = (oracles or {}).get("command_mining") or {}
    if not m:
        return "    command mining: — (not collected)"
    if m.get("available"):
        return f"    command mining: oracle available ({m.get('terminal')})"
    return f"    command mining: UNAVAILABLE — {m.get('unavailable_reason')}"


def _reasons(reasons: dict | None, last: dict | None = None) -> str:
    """Why it was quiet, most common first. The breakdown is the point: `context-too-short` means the
    advisor was invoked by something that was never a question, and reporting that as a DECLINE is what
    made the offer rate meaningless (see `advise.ledger.NOT_CONSIDERED`).
    """
    if not reasons:
        return "no silences yet"
    last = last or {}
    return ", ".join(f"{n}× {why}" + (f" (last {last[why]})" if why.startswith("crash:") and last.get(why) else "")
                     for why, n in sorted(reasons.items(), key=lambda kv: -kv[1]))


def _window(s: dict) -> str:
    """the span the NET is over, on the NET's own line: `over the last 168 h (from → to · N recalls)`."""
    frm, to = s.get("tokens_window_from"), s.get("tokens_window_to")
    if not (frm and to):
        return "(window unknown)"
    return (f"over the last {_n(s.get('tokens_window_hours'))} h ({frm[:16].replace('T', ' ')} → "
            f"{to[:16].replace('T', ' ')} · {_n(s.get('tokens_window_recalls'))} recalls)")


def _n(value, suffix: str = "") -> str:
    """A number, or `—` when it is genuinely unknown. Never a zero standing in for "no data"."""
    return "—" if value is None else f"{value:,}{suffix}"


def _api(api: dict | None) -> str:
    """The control API's state in one phrase. `unavailable` NAMES its reason — a capability that is simply
    missing teaches the user nothing about how to get it back.
    """
    if not api:
        return "—"
    if api.get("unavailable_reason"):
        return f"unavailable ({api['unavailable_reason']})"
    return "listening" if api.get("listening") else "not listening (daemon down, or older build)"


def render(s: dict) -> str:
    """The human view. Grouped by the question a developer is actually asking, in priority order: is it
    alive · what did it save me · is it capturing · is it trustworthy.
    """
    # a full disk is the FIRST line, above everything: nothing else here is reliable
    # while it is true, and a healthy disk is not mentioned at all (a gauge that always speaks is
    # wallpaper).
    if s.get("disk_ok") is False:
        from engram import disk as _disk
        _disk_head = (f"🚨 DISK FULL: {_disk.human(s['disk_free_bytes'])} free, below the "
                      f"{_disk.human(s['disk_floor_bytes'])} floor — every write is failing or about to "
                      f"(ENOSPC); nothing below is reliable until space is freed.\n")
    else:
        _disk_head = ""
    live = "running" if s["daemon_alive"] else "NOT RUNNING"
    tick = s["daemon_last_tick_age"] or "never"
    rate = s["advisor_offer_rate"]
    rate_s = "never ran" if rate is None else f"{round(100 * rate)}%"
    ok = lambda v: "—" if v is None else ("✅" if v else "❌")

    tail: list[str] = []
    if s.get("sync_enabled"):
        import textwrap

        from engram import notices
        tail = ["", "  IF YOU LOSE YOUR RECOVERY PHRASE"]
        tail += [f"    {line}" for line in textwrap.wrap(notices.UNRECOVERABLE, 74)]

    # 🚨 the refusal goes ABOVE the health header, for the reason the session line gives: every
    # number below can be accurate while the service refuses every write. Rendered from
    # `sync.auto.refusal`, the same single decision the SessionStart line renders — never re-derived.
    head: list[str] = []
    if (refused := s.get("service_refusal")):
        head = [f"🚨 THE SYNC SERVICE IS REFUSING WRITES — {refused}",
                "   your local store still works — only the upload is refused.", ""]

    return _disk_head + "\n".join(head + [
        f"🧠 Engram — {live} · {_n(s['pages'])} pages · last maintenance {tick}",
        f"   {s['store']}",
        f"   control API: {_api(s.get('control_api'))}",
        "",
        "  SAVED YOU  (conservative lower bounds, net of Engram's own cost)",
        f"    recall read {_n(s['recall_saved_pct'], '%')} fewer bytes than grepping for the same thing"
        f"  ({_n(s['recalls'])} recalls)",
        f"    ~{_n(s['tokens_saved_recall'])} tokens of file-reading avoided",
        f"    − {_n(s['tokens_cost_autosearch'])} injected  − {_n(s['tokens_cost_llm'])} spent on distillation",
        f"    = ~{_n(s['tokens_net'])} tokens NET  {_window(s)}",
        "",
        "  CAPTURED",
        f"    {_n(s['sessions_digested'])} sessions are durable memory"
        f"  ({_n(s['sessions_digested_this_week'])} this week, {_n(s['queued_digests'])} queued)",
        _mining(s.get("oracles")),
        "",
        "  ADVISOR  (it is supposed to be quiet — silence is the common case by design)",
        f"    ran {_n(s['advisor_invocations'])} times · scored {_n(s['advisor_considered'])} of them"
        f" · offered {_n(s['advisor_offers'])}  ⇒  {rate_s} of scored contexts",
        # three numbers, labelled by EVIDENCE STRENGTH and never summed. `attributed` is
        # the agent's own statement of cause (strongest, rarest); `co_occurring` is derived from
        # sealed offers + cites and is CORRELATIONAL, so it is an upper bound.
        f"    of those offers: {_n(s['advisor_co_occurring'])} were read in the same session "
        f"(derived, upper bound) · {_n(s['advisor_attributed'])} attributed by the agent "
        f"(strongest) · "
        f"{_n(s['advisor_used_declared'])} answered outright (self-reported)"
        # 🔑 NAMED ONLY WHEN THERE IS ONE. A permanent `0 unorderable` is wallpaper
        # and stops being read exactly when it starts being true; 0 is the live value today.
        + (f" · ⚠️ {_n(s['advisor_unorderable'])} pair(s) the clock could not order"
           if (s.get('advisor_unorderable') or 0) else ""),
        f"    stayed out of the way {_n(s['advisor_silences'])} times"
        + (f" since {s['advisor_since']}, all time" if s.get("advisor_since") else "")   # never a bare count
        + f"  ({_reasons(s.get('advisor_silence_reasons'), s.get('advisor_reason_last'))})",
        "",
        "  SPEND  (external LLM · this box · today)",
        f"    {_n(s['spend_in'])} in + {_n(s['spend_out'])} out = {_n(s['spend_today'])} tokens"
        f"{s['spend_budget_note']}{s['spend_usd_note']}",
        f"    30 days: {_n(s['spend_30d'])} tokens{s['spend_30d_usd']}",
        f"    {s['spend_by_op']}",
        "",
        # 🧩 The / layer was entirely invisible: frames, the engrams they still owe, and the
        # open anchors a cross-session thread grows from.
        "  FRAMES & THREADS",
        f"    {_n(s['frames'])} session-frames · {_n(s['frame_candidates'])} awaiting a typed engram"
        f" · {_n(s['open_anchors'])} open anchors",
        f"    {_n(s['threads'])} threads" + ("" if s['threads'] else
                                             "  (a thread needs a later frame that CLOSES an open one)"),
        f"    queue: {s['queue_note']}",
        "",
        "  TRUST",
        f"    hash chain {ok(s['chain_ok'])}   Bitcoin anchor {ok(s['anchor_ok'])}   "
        # ⚖️ Both numbers, and the advisory one is NAMED as advisory. Reporting only the sum said
        # "lint defects 692" where `engram lint` said 27 — the reader cannot tell a corpus that
        # degraded 25x from one that has 665 pages nothing links to, which is a different fact.
        f"private perms {ok(s['perms_ok'])}   lint defects {_n(s['lint_defects'])}"
        + (f" (+{_n(s['lint_advisories'])} advisory)" if s.get("lint_advisories") else ""),
    ] + _lessons(s) + _quality_pointer(s.get("quality_faults") or []) + tail)


def _lessons(s: dict) -> list:
    """The lesson nudge's three numbers, or NOTHING at all — see the comment at its call site."""
    offered = s.get("lessons_offered") or 0
    if not offered:
        return []
    return ["",
            "  LESSONS  (a self-assessment you voiced, handed back once)",
            f"    offered {_n(offered)} · {_n(s.get('lessons_linked'))} answered by a page that covers it"
            f" (linked) · {_n(s.get('lessons_saved_after_offer'))} pages written after an offer (no cause claimed)"]


def _quality_pointer(faults: list) -> list:
    """ONE line about corpus quality, and a POINTER — never the report itself (` §E`)."""
    if not faults:
        return []
    n = len(faults)
    # Reads the SAME shape `collect` publishes — dicts. Attribute access here is what made the
    # dataclass leak survive: the renderer was happy, and only a serialising caller ever found out.
    def _name(f) -> str:
        return f.get("name", "?") if isinstance(f, dict) else getattr(f, "name", "?")

    return ["", f"  ⚠️  {n} corpus-quality fault(s): "
                f"{', '.join(_name(f) for f in faults[:3])}  ·  run `engram doctor`"]
