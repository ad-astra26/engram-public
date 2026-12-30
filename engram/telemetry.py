"""Telemetry — Engram logs its own real numbers, so the article is written from production, not
guesses. Append-only `telemetry.jsonl` in the store; the daemon records a state snapshot each tick.
What each `ask` saved vs. a blind grep is a RECALL row, and those live in `engram/recalls.py`, which
never rotates; `summary` reads them from there.
"""
from __future__ import annotations


import json
from datetime import datetime, timedelta
from pathlib import Path
from engram import jsonl


def _path(store) -> Path:
    return store.root / "telemetry.jsonl"


MAX_BYTES = 4_000_000

#: What survives a rotation, as a fraction — enough recent history to stay useful, small enough that
#: rotation is rare rather than constant.
KEEP_FRACTION = 0.5


def _rotate_if_needed(store) -> None:
    from datetime import datetime as _dt
    import os

    path = _path(store)
    try:
        if not path.exists() or path.stat().st_size <= MAX_BYTES:
            return                                    # O(1): the common case never reads the file
    except OSError:
        return
    lines = jsonl.lines(path.read_text(encoding="utf-8"))
    keep_n = max(1, int(len(lines) * KEEP_FRACTION))
    keep, rolled = lines[-keep_n:], lines[:-keep_n]
    stamp = _dt.now().strftime("%Y%m%dT%H%M%S")
    with (store.root / f"telemetry-{stamp}.jsonl").open("a", encoding="utf-8") as f:
        f.write("\n".join(rolled) + "\n")
    from engram.paths import atomic_write
    atomic_write(path, "\n".join(keep) + "\n")       # the one writer


LOCK_WAIT_S = 0.25


def record(store, event: str, metrics: dict) -> None:
    """Append one timestamped telemetry line. Never raises into the caller's hot path."""
    try:
        line = {"ts": datetime.now().isoformat(), "event": event, **metrics}
        p = _path(store)
        p.parent.mkdir(parents=True, exist_ok=True)
        from engram.chain import _unlock, _wait_for_lock as _chain_wait_for_lock
        with p.open("a", encoding="utf-8") as f:
            if not _chain_wait_for_lock(f, LOCK_WAIT_S):
                raise TimeoutError(
                    f"the telemetry lock was held longer than {LOCK_WAIT_S}s — this line is dropped "
                    f"rather than made its caller wait")
            try:
                f.write(json.dumps(line) + "\n")
                f.flush()
            finally:
                _unlock(f)
        _rotate_if_needed(store)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("telemetry", "record", exc, advisory=True)


DEGRADE_EVENTS = ("arc-gate-degraded", "capture-degraded", "capture-seeded", "capture-foreign", "harvest-window-miss",
                  "identity-degraded")


def record_degraded(store, event: str, *, session: str | None, host_session: str | None = None, **fields) -> None:
    """Append one DEGRADE row — a bounded command gave up, or a heuristic missed — naming its session."""
    if event not in DEGRADE_EVENTS:
        raise ValueError(f"{event!r} is not a declared degrade event — add it to `telemetry.DEGRADE_EVENTS` "
                         f", or write it with `telemetry.record` if no session degraded")
    extra = {} if host_session is None else {"host_session": host_session}
    # event-unread-ok: the one degrade writer — `event` was checked against DEGRADE_EVENTS just above
    record(store, event, {"session": session, **extra, **fields})


def read_jsonl(p: Path, having: str | tuple[str, ...] = "") -> list[dict]:
    """Every record in ONE append-only JSONL file, torn lines skipped and SAID — `read_history`'s per-file
    reader.
    """
    if not p.exists():
        return []
    needles = tuple(n for n in ((having,) if isinstance(having, str) else having) if n)
    out, torn = [], 0
    for ln in jsonl.lines(p.read_text(encoding="utf-8", errors="replace")):
        if not ln.strip() or (needles and not any(n in ln for n in needles)):
            continue
        try:
            out.append(json.loads(ln))
        except ValueError:
            torn += 1
    if torn:
        from engram import logs as _logs
        _logs.get("telemetry").warning(
            "skipped %d torn line(s) in %s — a concurrent append was interrupted; the records "
            "before and after them are intact", torn, p.name)
    return out


def read_history(store, *, having: tuple[str, ...] = (), since: datetime | None = None) -> list[dict]:
    """Every record in EVERY telemetry file — the rotated `telemetry-<stamp>.jsonl` and the current one —
    once each, in `ts` order. Reads only. The ONE reader that sees past a rotation: `recalls._gather`
    and the NET read through it.
    """
    cur = _path(store)
    # the rotated names `_rotate_if_needed` writes: `telemetry-<stamp>.jsonl`, derived from the current path
    sources = sorted(cur.parent.glob(f"{cur.stem}-*{cur.suffix}"))
    if since is not None:
        def _may_hold(p: Path) -> bool:
            try:
                stamp = datetime.strptime(p.stem[len(cur.stem) + 1:], "%Y%m%dT%H%M%S")
            except ValueError:
                return True
            return stamp + timedelta(seconds=1) >= since
        sources = [p for p in sources if _may_hold(p)]
    cutoff = since.isoformat() if since is not None else ""
    seen: set[str] = set()
    out: list[dict] = []
    for src in [*sources, cur]:
        for row in read_jsonl(src, having=having):
            if cutoff and str(row.get("ts", "")) < cutoff:
                continue                    # before the window — never returned, whichever file holds it
            key = json.dumps(row, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
    out.sort(key=lambda r: str(r.get("ts", "")))    # stable: equal stamps keep their file order
    return out


#: ~4 bytes per token (English text, GPT-family tokenizers) — a deliberately conservative estimate.
BYTES_PER_TOKEN = 4

NET_WINDOW = timedelta(days=7)


def summary(store, *, now: datetime | None = None) -> dict:
    """Aggregate the numbers the article will quote — including the honest token-savings proxy."""
    # ⚠️ LOCAL imports — `arc` and `cli` import this module, so top-level ones are circular.
    from engram import arc as _arc, cli as _cli
    # 🔑 ONE WINDOW, ONE READ. Every telemetry file the window can reach (`read_history`), each
    # row kept only if its `ts` is inside the window. 🚨 This read the CURRENT file alone (`read_all`), so a rotation
    # silently shrank every counter below — three of them reversal conditions — and nothing said so.
    until = now or datetime.now()
    since = until - NET_WINDOW
    lo, hi = since.isoformat(), until.isoformat()

    def _in_window(r: dict) -> bool:
        return lo <= str(r.get("ts", "")) <= hi

    counted = ("tick", "session-start", "llm", "lesson",
               _arc.DEGRADED_EVENT, _cli.CAPTURE_DEGRADED_EVENT, _cli.CAPTURE_SEEDED_EVENT)
    rows = [r for r in read_history(store, having=tuple(f'"{e}"' for e in counted), since=since) if _in_window(r)]
    by_event = {e: [r for r in rows if r.get("event") == e] for e in counted}
    ticks = by_event["tick"]
    # recall rows have ONE home, which never rotates. Filtering the telemetry rows for them read
    # only the CURRENT file, so every rotation took recalls out of the published figures.
    from engram import recalls as _recalls
    recalls = _recalls.rows(store)
    starts = by_event["session-start"]
    # THE GATE'S REVERSAL CONDITION IS READ FROM HERE. A `degraded` row that nothing
    # aggregates is indistinguishable from a condition nobody wrote: "degraded events in normal
    # operation ⇒ the budget is too tight" needs a number, not a grep.
    degraded = by_event[_arc.DEGRADED_EVENT]
    # the same pairing for hook 1: a `capture` that abandoned a turn must be COUNTABLE,
    # or its reversal condition ("degraded events in normal operation") has no number to read.
    cap_degraded = by_event[_cli.CAPTURE_DEGRADED_EVENT]
    # What would reverse starting an unread file at its END: a capture that met a file with no
    # position. Non-zero in normal operation after the first day means `SessionStart` is not reaching `session-open`.
    cap_seeded = by_event[_cli.CAPTURE_SEEDED_EVENT]
    latest = ticks[-1] if ticks else {}

    _lessons = by_event["lesson"]
    lesson_offered = sum(1 for r in _lessons if r.get("phase") == "offered")
    lesson_saved = [r for r in _lessons if r.get("phase") == "saved"]

    from engram import counterfactual as _cf
    measured = [r for r in recalls if r.get("cf_corpus") == _cf.CORPUS]
    # the bytes kept out of context, by `recall_savings`' own row rule; never `bytes_saved`.
    bytes_saved, _ = _cf.recall_saved_bytes(measured, store.pages_dir)
    grep_total = sum(r.get("grep_bytes", 0) for r in measured) or 1
    grep_line_total = sum(r.get("grep_line_bytes", 0) for r in measured)  # the raw-lines lower bound
    # 🔑 THE NET'S THREE TERMS, FROM ONE WINDOW: saved from the recall home's rows inside it, injected and
    # spent from the window's rows.
    win_recalls = [r for r in measured if _in_window(r)]
    inject_bytes = sum(r.get("injected_bytes", 0) for r in starts)
    llm_spent = sum(r.get("tokens", 0) for r in by_event["llm"])  # external LLM cost

    _saved_pct, _saved_rows = _cf.recall_savings(measured, store.pages_dir)
    # tokens NOT read vs a blind grep (lower bound), over the window
    tok_saved = _cf.recall_saved_bytes(win_recalls, store.pages_dir)[0] // BYTES_PER_TOKEN
    tok_injected = inject_bytes // BYTES_PER_TOKEN         # tokens the autosearch hook COSTS
    return {
        "lessons_offered": lesson_offered,
        "lessons_linked": sum(1 for r in lesson_saved if r.get("linked")),
        "lessons_saved_after_offer": sum(1 for r in lesson_saved if (r.get("offers") or 0) > 0),
        "est_llm_tokens_spent": llm_spent,               # deepseek/ollama spend on digest+atomize (curation)
        "est_tokens_net_of_llm": tok_saved - tok_injected - llm_spent,
        # the window every telemetry figure is over. A surface printing one prints these.
        "net_window_from": since.isoformat(timespec="seconds"),
        "net_window_to": until.isoformat(timespec="seconds"),
        "net_window_hours": round(NET_WINDOW.total_seconds() / 3600),
        "net_window_recalls": len(win_recalls),
        "ticks": len(ticks),
        "arc_gate_degraded": len(degraded),              # what would reverse the gate's time bound reads THIS
        "capture_degraded": len(cap_degraded),           # … and the capture's time bound
        "capture_seeded": len(cap_seeded),               # … and starting an unread file at its END
        "recalls": len(recalls),
        # The savings figures below are derived from THESE rows only — stated so a reader can see
        # what the average is over, rather than assuming it covers every recall ever made.
        "recalls_measured": len(measured),
        "recalls_before_corpus_correction": len(recalls) - len(measured),
        "session_starts": len(starts),
        "pages_now": latest.get("pages"),
        "recall_bytes_saved_total": bytes_saved,
        "recall_saved_pct": round(_saved_pct) if _saved_pct is not None else None,
        # The sample is stated, never implied: a percentage whose row count is unknown cannot
        # be checked, and this one is quoted publicly.
        "recall_saved_rows": _saved_rows,
        "grep_matching_files_bytes": grep_total if measured else None,   # the honest counterfactual
        "grep_matching_lines_bytes": grep_line_total,                    # the raw-lines lower bound
        # the token-savings proxy, a before/after question, stated as a conservative lower bound:
        "est_tokens_saved_recall": tok_saved,
        "est_tokens_injected_autosearch": tok_injected,
        "est_tokens_net_saved": tok_saved - tok_injected,
        **_advisor(store),
    }


def _advisor(store) -> dict:
    """The advisor's live offer rate: offers over every run, silent ones included, from the chains."""
    try:
        from engram.advise import ledger
        c = ledger.counts(store)
        considered = c["considered"]
        return {"advisor_offers_by_checkpoint": ledger.offers_by_checkpoint(store),
                "advisor_offers": c["offers"], "advisor_silences": c["silences"],
                "advisor_invocations": c["invocations"], "advisor_considered": considered,
                # over CONSIDERED contexts, not over every invocation — see `ledger.NOT_CONSIDERED`.
                "advisor_offer_rate": round(c["offers"] / considered, 4) if considered else None,
                "advisor_silence_reasons": c["reasons"],
                "advisor_reason_last": c["reason_last"], "advisor_since": c["since"],
                **{f"advisor_{k}": v for k, v in ledger.funnel(store).items()}}
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("telemetry", "advisor", exc, advisory=True)
        return {"advisor_offers": 0, "advisor_silences": 0, "advisor_invocations": 0,
                "advisor_considered": 0, "advisor_offer_rate": None, "advisor_silence_reasons": {},
                "advisor_reason_last": {}, "advisor_since": None}


def _rate(value: float | None) -> str:
    """`None` prints as "never ran", never as 0% — see `_advisor` for why the two must stay distinct."""
    return "never ran" if value is None else f"{round(100 * value)}%"


def report(store) -> str:
    """A markdown appendix for the article — real numbers, honest caveats."""
    s = summary(store)
    return (
        "## Engram — live telemetry (production, not illustrative)\n\n"
        f"- Window: the last {s['net_window_hours']} h ({s['net_window_from']} → {s['net_window_to']}) — the "
        f"counts and token figures below; the recall count and the savings % cover every recall in the recall home\n"
        f"- Pages: **{s['pages_now']}** · daemon ticks: {s['ticks']} · recalls: {s['recalls']} · "
        f"session-starts: {s['session_starts']}\n"
        f"- Recall reads **{s['recall_saved_pct']}% fewer bytes** than reading every page a blind grep "
        f"MATCHES (grep -rl + read — a matching line alone is not usable knowledge; "
        f"{s['recall_bytes_saved_total']:,} B net vs {s['grep_matching_files_bytes'] or 0:,} B), "
        # The basis is stated INLINE, not in a footnote: this figure is quoted publicly, and a
        # percentage whose denominator is unstated is the shape of every misleading benchmark.
        f"over **{s['recalls_measured']} of {s['recalls']}** recalls — the baseline counts only pages "
        f"recall could actually return. The other {s['recalls_before_corpus_correction']} predate that "
        f"correction, when the baseline also swept raw transcripts recall may never "
        f"surface and was ~92x too large; they are kept but not summed, because adding them would "
        f"report a change of DEFINITION as a trend. "
        f"Vs grep's RAW matching lines ({s['grep_matching_lines_bytes']:,} B) recall reads more — a "
        f"line is a fragment; the honest comparison is against the pages an agent must actually read.\n"
        f"- **Token-savings proxy (conservative lower bound, ~{BYTES_PER_TOKEN} B/token):** "
        f"~**{s['est_tokens_saved_recall']:,}** tokens of file-reading avoided; "
        f"autosearch injection cost ~{s['est_tokens_injected_autosearch']:,}.\n"
        f"- **External LLM cost (deepseek/ollama on digest+atomize — the price a runner pays):** "
        f"~{s['est_llm_tokens_spent']:,} tokens.\n"
        f"- **NET of everything (savings − injection − LLM spend): ~{s['est_tokens_net_of_llm']:,} tokens** "
        f"over the last {s['net_window_hours']} h ({s['net_window_from']} → {s['net_window_to']}, "
        f"{s['net_window_recalls']} recalls) — the token figures above are over the same window.\n"
        f"- **Advisor (all time{', since ' + s['advisor_since'] if s.get('advisor_since') else ''}):** "
        f"{s['advisor_offers']} offers · {s['advisor_silences']} silences · "
        f"offer rate {_rate(s['advisor_offer_rate'])} — from the sealed chains, not a hand-kept "
        f"list of magic strings.\n\n"
        "> Honest notes: recall savings RECUR (every query); the LLM cost is ONE-TIME per page (digest/"
        "atomize) and amortizes over reuses — so a running net understates it once a page is curated. "
        "This proxy also ignores re-derivation avoided (understates savings). Headline %% = the scoped "
        "benchmark. **Pre-publish: evaluate a local/small model to drop the external LLM cost to ~0.**\n"
    )
