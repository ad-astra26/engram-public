"""THE REPLAY CORPUS — one row per `advise` call, carrying WHAT IT RANKED ON."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from engram import jsonl

#: Under the store, beside the chains. The store is gitignored and never pushed.
DIR = "advise"
#: How much context text a row keeps. Long enough for a real prompt, bounded so one pathological
#: paste cannot dominate a day's corpus. A row that hits it says so and is EXCLUDED from replay
#: rather than silently compared — a truncated input reproduces a different decision.
MAX_CONTEXT = 4000
#: How many ranked candidates a row keeps. The question the corpus answers is *"was the right page
#: rank 2?"*, and five is past where that is ever true; the full list would multiply a hot-path write
#: by the size of the corpus.
TOP_N = 5


def dir_for(root) -> Path:
    return Path(root) / DIR


def path_for(root, day: "date | None" = None) -> Path:
    """One file per day. Rotation is by NAME, never by a size check — a size check reads the file it is
    about to append to, on a path that runs thousands of times a day.
    """
    return dir_for(root) / f"replay-{(day or date.today()).isoformat()}.jsonl"


def corpus_stamp(store) -> str:
    """A CHANGE DETECTOR for the index the call ranked against — **never a content hash**, and the name
    says so on purpose (do not call it a fingerprint if it cannot prove identity).
    """
    parts = []
    for ns in store.searched_namespaces():
        p = store.index_path_for(ns)
        try:
            st = p.stat()
            parts.append(f"{ns}:{st.st_size}:{int(st.st_mtime)}")
        except OSError:
            parts.append(f"{ns}:-")
    return ";".join(parts)


def _scrubbed(context: str) -> tuple[str, bool]:
    """`(text, truncated)` — the context as it may be stored. Empty text on a scrub failure, NEVER raw."""
    text = context or ""
    if not text.strip():
        return "", False
    try:
        from engram import secrets as _secrets
        text, _findings = _secrets.redact(text)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("advise", "scrubbing a replay context", exc, advisory=True)
        return "", False                    # cannot scrub ⇒ store NOTHING, never raw
    return text[:MAX_CONTEXT], len(text) > MAX_CONTEXT


def record(store, *, session: str, project: str, checkpoint: str, context: str,
           raw_command: bool, k: int, verdict, offers_at: "list | None" = None) -> bool:
    """Append ONE row for this call — offer AND silence. Returns whether a row was written."""
    try:
        text, truncated = _scrubbed(context)
        row = {
            # UTC with its offset: a naive local time compared against an `hlc` misplaces every
            # exclusion on a box that is not on UTC.
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "offers_at": offers_at,
            "session": session or "", "project": project or "",
            "checkpoint": checkpoint, "raw_command": bool(raw_command), "k": int(k),
            "context": text, "context_bytes": len(context or ""), "truncated": truncated,
            "decision": "offer" if verdict.offered else "silence",
            "page": verdict.card.name if verdict.card else "",
            "reason": verdict.reason or "",
            "best_score": round(verdict.best_score, 4),
            "via_interpretation": verdict.via_interpretation,
            "via_pattern": verdict.via_pattern,
            "corpus": corpus_stamp(store),
            # 🔑 THE HALF THAT DID NOT EXIST: what was ranked, and on what.
            "considered": [{"name": c.name, "score": round(c.score, 4), "home": round(c.home, 3),
                            "terms": c.terms, "route": c.route}
                           for c in (verdict.considered or ())[:TOP_N]],
            "counts": dict(verdict.counts or {}),
        }
        p = path_for(store.root)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except Exception as exc:                # noqa: BLE001 — an instrument may never break the hook
        from engram import logs as _logs
        _logs.swallowed("advise", "recording an advise decision", exc, advisory=True)
        return False


def read(root, days: int | None = None):
    """Every recorded row, oldest file first. `days` keeps only the most recent N files."""
    files = sorted(dir_for(root).glob("replay-*.jsonl")) if dir_for(root).exists() else []
    for f in files[-days:] if days else files:
        for line in jsonl.lines(f.read_text(encoding="utf-8", errors="replace")):   # rows are written raw
            if line.strip():
                try:
                    yield json.loads(line)
                except ValueError:
                    continue                # a torn tail line is not a reason to lose the corpus


# ── THE REPLAY ITSELF — a weight change is admissible only against this ──────────────

#: What a rerun can say. ⚖️ `corpus-moved` and `dedup` are RESULTS, not failures: a replay that
#: silently compared across a changed index, or that pretended to reproduce a session-dedup it cannot
#: see, would be the false green this whole corpus exists to prevent.
SAME, DIFFERS, MOVED, DEDUP, UNREPLAYABLE = "same", "differs", "corpus-moved", "dedup", "not-replayable"
BYPASSED = "bypassed-ranker"


def exclusions_at(store, row: dict) -> tuple[frozenset, str]:
    """`(pages already offered to the row's session when it was decided, how)`."""
    import json as _json

    from engram.advise import ledger as _ledger
    from engram.chain import Chain

    session = row.get("session", "")
    own = row.get("page", "") if row.get("decision") == "offer" else ""
    pages: set = set()
    if row.get("offers_at"):
        limits = {name: size for name, size, _mtime in row["offers_at"]}
        for f in Chain(store.chain_path(_ledger.CHAIN))._device_files():
            size = limits.get(f"{f.parent.name}/{f.name}")
            if not size:
                continue
            with f.open("rb") as fh:
                prefix = fh.read(size)
            for line in jsonl.lines(prefix.decode("utf-8", errors="replace")):
                try:
                    ev = _json.loads(line)
                except ValueError:
                    continue
                if (ev.get("kind") == _ledger.OFFER
                        and str(ev.get("content_hash", "")).split(_ledger.EDGE_SEP)[0] == session):
                    pages.add(ev.get("page", ""))
        return frozenset(pages - {own, ""}), "exact"

    try:
        t = datetime.fromisoformat(row.get("ts", ""))
        if t.tzinfo is None:
            t = t.astimezone()                  # a historical naive stamp was written in box-local time
        cut_ms = t.timestamp() * 1000.0
    except ValueError:
        return frozenset(), "none"
    for ev in Chain(store.chain_path(_ledger.CHAIN)).events():
        if (ev.kind == _ledger.OFFER and ev.hlc
                and ev.content_hash.split(_ledger.EDGE_SEP)[0] == session
                and float(ev.hlc) < cut_ms):
            pages.add(ev.page)
    return frozenset(pages - {own, ""}), "approx"


def rerun(store, row: dict, exclude: "frozenset | None" = None) -> tuple[str, str]:
    """Re-run one recorded call through the PRODUCT ranker. `(status, detail)`."""
    from engram.advise import core as _core

    if row.get("truncated"):
        return UNREPLAYABLE, "the context was truncated at MAX_CONTEXT"
    if row.get("via_interpretation") or row.get("via_pattern"):
        return BYPASSED, "the context or pattern layer answered before the ranker ran"
    if exclude is None:
        exclude, how = exclusions_at(store, row)
    else:
        how = "given"
    if row.get("reason") == _core.SILENCE_ALL_EXCLUDED and how == "none":
        return DEDUP, "the recorded decision was the per-session dedup and its exclusions cannot be rebuilt"
    if row.get("corpus") and row["corpus"] != corpus_stamp(store):
        return MOVED, f"index changed since the row was written ({row.get('corpus')})"

    ev = _core.Evidence()
    v = _core._decide(store, row.get("context", ""), row.get("project") or None,
                      row.get("checkpoint", ""), set(exclude), None, 1,
                      bool(row.get("raw_command")), ev, False)
    got = (v.card.name if v.card else "", v.reason or "")
    want = (row.get("page", ""), row.get("reason", ""))
    return (SAME, f"exclusions:{how}") if got == want else (DIFFERS, f"exclusions:{how} {want} -> {got}")


def ab(store, row: dict, candidate) -> tuple[str, str]:
    """Replay ONE row twice on TODAY's index — baseline, then under `candidate`."""
    from engram.advise import core as _core

    if row.get("truncated"):
        return UNREPLAYABLE, "the context was truncated at MAX_CONTEXT"
    if row.get("via_interpretation") or row.get("via_pattern"):
        return BYPASSED, "the context or pattern layer answered before the ranker ran"
    exclude, how = exclusions_at(store, row)

    def _run():
        v = _core._decide(store, row.get("context", ""), row.get("project") or None,
                          row.get("checkpoint", ""), set(exclude), None, 1,
                          bool(row.get("raw_command")), _core.Evidence(), False)
        return (v.card.name if v.card else "", v.reason or "")

    base = _run()
    with candidate:
        cand = _run()
    return (SAME, f"exclusions:{how}") if base == cand else (DIFFERS, f"exclusions:{how} {base} -> {cand}")
