"""THE THREE LOOPS — what the daemon does with the queue."""
from __future__ import annotations

import re

from pathlib import Path

#: The stamp a repair records on the durable node, so a second device does not redo it.
BY_DELETION, BY_FAILED_ASK, BY_REFINE = "deletion-reconciler", "failed-ask-miner", "refine-miner"
#: The GAP route: a failed ask that nothing answers, distilled from its own evidence.
BY_GAP = "gap-miner"


# ── 1 · DELETION RECONCILIATION — correctness before improvement ──────────────────────────────────

def dangling_edges(root: Path) -> list[tuple[str, str, str]]:
    """`[(node_id, interpretation_hash, engram)]` for edges whose target no longer exists."""
    from engram import context as _context, rename as _rename
    from engram.store import Store
    store = Store(root)
    live = {p.name for p in store.pages()}
    try:
        mapping = _rename.rename_map(store)          # old name -> current name
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("miners", "reading the rename map (stale links will not be repointed)", exc, advisory=False)
        mapping = {}
    out: list[tuple[str, str, str]] = []
    for node in _context.all_contexts(root):
        for interp in node.interpretations:
            for engram in interp.answers:
                if engram in live or mapping.get(engram) in live:
                    continue
                out.append((node.id, interp.hash, engram))
    return out


def reconcile_deletions(root: Path) -> dict:
    """Repoint renamed targets, drop truly-dead ones, and report what became a live question."""
    from engram import context as _context, rename as _rename
    from engram.store import Store
    store = Store(root)
    live = {p.name for p in store.pages()}
    try:
        mapping = _rename.rename_map(store)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("miners", "reading the rename map (stale links will not be repointed)", exc, advisory=False)
        mapping = {}
    out = {"repointed": 0, "dropped": 0, "orphaned": 0}

    for node in _context.all_contexts(root):
        changed = False
        for interp in node.interpretations:
            had_answers = bool(interp.answers)
            kept: list[str] = []
            for engram in interp.answers:
                if engram in live:
                    kept.append(engram)
                elif mapping.get(engram) in live:
                    kept.append(mapping[engram])     # a RENAME, not a deletion
                    out["repointed"] += 1
                    changed = True
                else:
                    out["dropped"] += 1              # the page is gone; the edge was a lie
                    changed = True
            if kept != interp.answers:
                interp.answers = kept
                interp.disputed = {k: v for k, v in interp.disputed.items() if k in kept}
            if had_answers and not kept:
                out["orphaned"] += 1                 # a live question with no answer
        if changed:
            _context.save(root, node)
    if out["repointed"] or out["dropped"]:
        _context._refresh_index(root)
    return out


# ── 2 · FAILED ASK — repair the unreachable ───────────────────────────────────────────────────────

def repair_failed_ask(root: Path, record: dict, propose) -> dict | None:
    """Find an engram for a question that found nothing, and ADD the edge."""
    from engram import context as _context
    subject = record.get("subject") or {}
    node_id = subject.get("id")
    if subject.get("kind") != "context" or not node_id:
        return None
    node = next((c for c in _context.all_contexts(root) if c.id == node_id), None)
    if node is None:
        return None
    interp = next((i for i in node.interpretations if not i.answers), None)
    if interp is None:
        return {"by": BY_FAILED_ASK, "result": "already answered"}

    from engram.store import Store
    _live = {p.name for p in Store(root).pages()}

    _pool: dict[str, dict] = {}
    for _i in node.interpretations:
        for _n, _m in (_i.proposed or {}).items():
            if int((_m or {}).get("count", 0)) > int((_pool.get(_n) or {}).get("count", 0)):
                _pool[_n] = _m
    _candidates = [n for n, _m in sorted(_pool.items(),
                                         key=lambda kv: -int((kv[1] or {}).get("count", 0)))
                   if n in _live and n not in interp.answers]

    name = ""
    try:
        name = propose(interp.ask, record.get("before_context", ""),
                       record.get("after_context", ""), _candidates) or ""
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("miners", "proposing an answer for a failed ask", exc, advisory=False)

    if not name or name not in _live:
        # An unresolvable proposal is NOT written. A `answers` edge means *an ask succeeded with this
        # engram*; inventing one would put inference into the only edge type retrieval walks.
        return {"by": BY_FAILED_ASK, "result": "no answer found"}

    _from_proposal = name in _pool
    interp.answers.append(name)
    for _i in node.interpretations:   # the model chose a standing proposal — clear it wherever it
        _i.proposed.pop(name, None)   # was proposed, or the next rebuild re-asserts a settled edge
    _context.save(root, node)
    _context._refresh_index(root)
    # ③ whether proposals HELP must be a NUMBER, not an opinion — it is what decides whether the
    # co-citation prior earns its keep, and it is this phase's own reversal condition.
    return {"by": BY_FAILED_ASK,
            "result": f"linked {name}" + (" — from a standing proposal" if _from_proposal else "")}


def fill_gap(root: Path, record: dict, distil=None) -> dict | None:
    """The THIRD failure signal: nothing answers this ask, so distil an engram FROM ITS EVIDENCE."""
    from engram import authoring as _authoring, context as _context, logs as _logs

    after = (record.get("after_context") or "").strip()
    subject = record.get("subject") or {}
    node_id = subject.get("id")
    if subject.get("kind") != "context" or not node_id:
        return None
    if not after:
        # ⚠️ The bound that keeps this honest. Without evidence there is nothing to distil FROM, and
        # a model asked to answer anyway will answer — that is job #8's lesson, not a hypothetical.
        return {"by": BY_GAP, "result": "no evidence: the ask has no after-context to distil from"}
    node = next((c for c in _context.all_contexts(root) if c.id == node_id), None)
    if node is None:
        return None
    interp = next((i for i in node.interpretations if not i.answers), None)
    if interp is None:
        return {"by": BY_GAP, "result": "already answered"}

    proposed = None
    try:
        proposed = distil(interp.ask, after) if distil else None
    except Exception as exc:                      # noqa: BLE001
        # Reported, never silent: a distiller that raises must not read as a model finding nothing.
        _logs.swallowed("miners", "distilling an engram for a knowledge gap", exc, advisory=False)
        return {"by": BY_GAP, "result": "the distiller raised"}
    if not proposed:
        return {"by": BY_GAP, "result": "abstained: the evidence carries no answer"}

    kind, slots = proposed
    try:
        path = _authoring.save_typed(root, kind, dict(slots), project=record.get("project") or "",
                                     context=interp.ask, context_src=_context.SRC_ASK, writer="producer")
    except Exception as exc:                      # noqa: BLE001 — a refused proposal is the RATIFIER
        _logs.swallowed("miners", f"writing a {kind} distilled from a knowledge gap", exc,
                        advisory=True)
        return {"by": BY_GAP, "result": f"refused by the schema: {type(exc).__name__}"}

    # ③ THE GAP MUST ACTUALLY CLOSE. Writing the page and leaving the ask unanswered means the same
    # question fails again tomorrow and distils a second copy — which is how a corpus accretes.
    interp.answers.append(path.stem)
    _context.save(root, node)
    _context._refresh_index(root)
    return {"by": BY_GAP, "result": f"distilled {path.stem} from the gap's own evidence"}


# ── 3 · REFINE — propose links from CO-CITATION, and let usage ratify ─────────────────────────────

#: the predicate moved to `naming.is_meaningful_ask` and the guard moved to the
#: DOOR (`context.remember`). This deferral keeps the producer refusing the rows already on disk:
#: decay never destroys, so the 83 that exist are not going anywhere.
from engram.naming import is_meaningful_ask  # noqa: E402  (one home, re-exported)


def propose_links(root: Path, min_strength: int = 2) -> int:
    """Suggest `answers` edges from observed co-citation: the daemon PROPOSES; usage RATIFIES."""
    from engram import context as _context
    from engram.links import observed_strength
    from engram.store import Store
    try:
        strength = observed_strength(Store(root)) or {}
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("miners", "reading observed link strength", exc)
        return 0
    from datetime import date
    today = date.today().isoformat()
    queued = 0
    for node in _context.all_contexts(root):
        touched = False
        for interp in node.interpretations:
            _junk = not is_meaningful_ask(interp.ask)
            fresh: dict[str, dict] = {}
            for answer in ([] if _junk else list(interp.answers)):
                for (a, b), n in strength.items():
                    if n < min_strength:
                        continue
                    other = b if a == answer else (a if b == answer else None)
                    if not other or other in interp.answers:
                        continue
                    prior = interp.proposed.get(other) or {}
                    fresh[other] = {"count": n,
                                    # keep the ORIGINAL date: `since` records when the evidence first
                                    # crossed the bar, and re-deriving must not make it look new.
                                    "since": prior.get("since") or today,
                                    "why": f"co-cited with {answer} x{n}"}
            if fresh != interp.proposed:
                interp.proposed = fresh
                touched = True
            queued += len(fresh)
        if touched:
            _context.save(root, node)
    return queued


# ── THE DRAIN — one dispatcher, the daemon's queues in order ───────────────────────────

def drain(root: Path, record: dict, propose=None, llm_fn=None,
          deadline: float | None = None) -> tuple[int, dict | None]:
    """Do one queued work item. Returns `(tokens spent, result)` for `lanes.work_cycle`."""
    from engram import commands as _commands, llm as _llm, queue as _queue
    before = _llm.TOKENS_TOTAL
    spent, result = _dispatch(root, record, propose, llm_fn, _commands, _queue, deadline=deadline)
    return (_llm.TOKENS_TOTAL - before) or spent, result


def _distil_for(llm_fn):
    """Adapt the lane's raw `llm_fn` into `distil(ask, after) -> (kind, slots) | None`."""
    if llm_fn is None:
        return None

    def distil(ask: str, after: str):
        from engram import schema as _schema
        prompt = (
            "You are reading the turns that FOLLOWED a question nobody could answer from memory.\n"
            "FIRST decide one thing: do these turns actually contain the answer?\n"
            "If they do NOT, reply with exactly: NONE\n"
            "Do not explain, do not guess, do not answer from your own knowledge — only from the "
            "turns below.\n\n"
            f"QUESTION: {ask}\n\nTURNS:\n{after[:6000]}\n\n"
            "If they DO contain the answer, reply with a gotcha in exactly these four lines:\n"
            "TRAP: <what looks fine but is not>\n"
            "TELL: <how you recognise it in the moment>\n"
            "FIX: <what to do instead>\n"
            "EVIDENCE: <the measurement or incident, quoted from the turns>")
        out = (llm_fn(prompt, "distil") or "").strip()
        if not out or out.upper().startswith("NONE"):
            return None
        slots = {}
        for line in out.splitlines():
            for key in ("trap", "tell", "fix", "evidence"):
                if line.upper().startswith(key.upper() + ":"):
                    slots[key] = line.split(":", 1)[1].strip()
        return ("gotcha", slots)

    return distil


def _stopped_at_the_deadline(fstats: dict, who: str, sid: str):
    """What a framing pass that stopped at the cycle's deadline returns, or `False` when it did not."""
    if not (fstats.get("deadline_stop") and fstats.get("remaining")):
        return False
    if not fstats.get("judged"):
        return 0, None
    return 0, {"by": who, "more": True,
               "result": f"{fstats['judged']} segment(s) of {sid[:8]} judged, {fstats['remaining']} left — "
                         f"stopped at the cycle deadline, continues next cycle"}


def _dispatch(root: Path, record: dict, propose, llm_fn, _commands, _queue,
              deadline: float | None = None) -> tuple[int, dict | None]:
    """The type switch. Split from `drain` so the token DELTA wraps every branch, not just the ones
    somebody remembered to instrument — a meter you have to opt into is the one that reads zero.
    """
    rtype = record.get("type")
    if rtype == _queue.FAILED_ASK:
        repaired = repair_failed_ask(root, record, propose or (lambda *a: ""))
        if (repaired or {}).get("result") == "no answer found":
            return 0, fill_gap(root, record, distil=_distil_for(llm_fn))
        return 0, repaired
    if rtype == _queue.COMMAND_CANDIDATE:
        name = _commands.draft(root, record, llm_fn or (lambda _p, _op="": ""))
        return 0, {"by": "command-miner", "result": f"wrote {name}" if name else "already known"}
    if rtype == _queue.FRAME_CANDIDATE:
        from engram import frames as _frames
        page = (root / "pages" / f"{(record.get('subject') or {}).get('frame', '')}.md")
        if not page.exists():
            return 0, {"by": "frame-judge", "result": "frame is gone"}
        _project = (record.get("subject") or {}).get("project", "")
        # `frame-candidate` is the THREAD judge's alone now; a session frame is `frame-distil` (below).
        _jstats: dict = {}
        made = _frames.judge_frame(root, page, _project, llm_fn=llm_fn, stats=_jstats)
        if _jstats.get("failed"):
            return 0, None
        return 0, {"by": "frame-judge",
                   "result": f"wrote {made.stem}" if made else "earned no kind"}
    if rtype == _queue.FRAME_DISTIL:
        from engram import frames as _frames
        from engram import llm as _llm
        page = (root / "pages" / f"{(record.get('subject') or {}).get('frame', '')}.md")
        if not page.exists():
            return 0, {"by": "frame-distil", "result": "frame is gone"}
        _said: dict = {}
        with _llm.availability_scope() as _endpoint:
            made = _frames.distil(root, page, (record.get("subject") or {}).get("project", ""), llm_fn=llm_fn,
                                  said=_said)
        # a refusal never counts. Nor does a distillation that did not try (`why` is empty).
        if made or (_said.get("why") and not _endpoint["unavailable"]):
            _frames.record_framing_attempt(root, page.stem, wrote=1 if made else 0,
                                           key=_frames.DISTIL_ATTEMPTS_KEY, why=_said.get("why", ""))
        return 0, {"by": "frame-distil", "result": f"wrote {made.stem}" if made else "earned no kind"}
    if rtype == _queue.SESSION_TO_FRAME:
        from engram import frames as _frames
        from engram.store import Store as _Store
        subject = record.get("subject") or {}
        sid, project = subject.get("session", ""), subject.get("project", "")
        # a JOINED page is framed up to its head — read off the page, the one home of that fact.
        through = _frames.through_of(_Store(root), sid) if sid else ""
        if not sid or not _frames.needs_framing(root, _Store(root), sid, through=through):
            return 0, {"by": "session-framer", "result": "already framed"}
        _fstats: dict = {}
        built = _frames.build(root, sid, project, llm_fn=llm_fn, stats=_fstats, deadline=deadline)
        _yield = _stopped_at_the_deadline(_fstats, "session-framer", sid)
        if _yield:
            return _yield
        from engram import threads as _threads
        _threads.sweep(root, project, deadline=deadline)
        _why = ""
        if not built and _fstats.get("refused"):
            _why = " — refused: " + ", ".join(
                f"{k[len('refused_'):]}={v}" for k, v in sorted(_fstats.items())
                if k.startswith("refused_") and v)
        # the durable record names what framing this session REALLY cost.
        _cost = f" · {_fstats['tokens_spent']:,} tokens" if _fstats.get("tokens_spent") else ""
        return 0, {"by": "session-framer",
                   "result": f"{len(built)} frame(s) from {sid[:8]}{_why}{_cost}"}
    if rtype == _queue.SESSION_CHECKPOINT:
        # ── a session that has NOT ended is framed up to what it has finished ─────────────────────────
        # Render the page from the trace AS IT STANDS (in place; `checkpoint=True` — marked as one, and this job frames it), frame with
        # the segment in flight held back, sweep threads. Never `trace.delete`, never `session-end`'s steps.
        from engram import digest as _digest, frames as _frames, threads as _threads
        subject = record.get("subject") or {}
        sid, project = subject.get("session", ""), subject.get("project", "")
        page = _digest.page_from_trace(root, sid, project, route="capture", checkpoint=True) if sid else None
        if page is None:
            return 0, {"by": "session-checkpoint", "result": "nothing recorded yet"}
        _fstats: dict = {}
        built = _frames.build(root, sid, project, llm_fn=llm_fn, hold_back_last=True, stats=_fstats,
                              deadline=deadline)
        _yield = _stopped_at_the_deadline(_fstats, "session-checkpoint", sid)
        if _yield:
            return _yield
        _threads.sweep(root, project, deadline=deadline)
        return 0, {"by": "session-checkpoint", "result": f"{len(built)} frame(s) from {sid[:8]} at a checkpoint"}
    if rtype == _queue.DISPUTE:
        return 0, adjudicate_dispute(root, record, llm_fn)
    if rtype in _queue.UNBUILT:
        _logs = __import__("engram.logs", fromlist=["logs"])
        _logs.swallowed("miners", f"draining {rtype!r}", RuntimeError(
            f"queue type {rtype!r} is DECLARED UNBUILT: {_queue.UNBUILT[rtype]}"), advisory=True)
        return 0, {"by": "miners", "result": f"{rtype} is declared UNBUILT — nothing drained it"}
    from engram import logs as _logs
    _logs.swallowed("miners", f"draining record type {rtype!r}", ValueError("unknown queue type"))
    return 0, None


# ── 4 · THE JUDGE — a suspicion becomes a VERDICT ────────────────────────────────────────────────

VERDICT_PROMPT = (
    "QUESTION\n{question}\n\n"
    "TEXT — from a page called `{engram}`:\n{excerpt}\n\n"
    "Reply with EXACTLY ONE WORD, and nothing else. The only three replies that exist are UNCLEAR, "
    "ANSWERS and UNRELATED. Never reply YES, NO, ENOUGH, MUST, or any other word.\n\n"
    "DECIDE THIS FIRST, before the other two: is the text ABOUT the question's subject while "
    "stopping short of settling it — you can see it is the right area and still cannot tell? "
    "If so, your entire reply is:\n"
    "  UNCLEAR\n"
    "A text that says nothing bearing on the question is NOT that case: saying nothing about it IS "
    "enough to decide, and the reply is UNRELATED.\n\n"
    "OTHERWISE reply with exactly one of:\n"
    "  ANSWERS    — someone asking that question would have it answered by this text. Sharing a "
    "topic is not answering.\n"
    "  UNRELATED  — it does not answer it."
)

#: v1's literals, kept ONLY to read old queue records and old transcripts. New verdicts use the
#: v2 words, which say what they mean instead of inverting it.
_LEGACY_VERDICT_WORDS = {"CONFIRMED": "UNRELATED", "DENIED": "ANSWERS"}


WHOLE_PAGE_UNDER = 4000


def _page_excerpt(root: Path, name: str, question: str, width: int = 700) -> str:
    """The part of `name` that BEARS ON `question` — `""` if the page cannot be read."""
    from engram.store import Store as _Store
    page = next((p for p in _Store(root).pages() if p.name == name), None)
    if page is None:
        return ""
    return bearing_excerpt(page, question, width=width)


def _mentions(term: str, text: str) -> bool:
    import re as _re
    return _re.search(r"\b" + _re.escape(term), text, _re.I) is not None


def bearing_excerpt(page, question: str, *, width: int = 700,
                    whole_page_under: int = WHOLE_PAGE_UNDER) -> str:
    """The part of `page` that BEARS ON `question` — **the one implementation**."""
    import re as _re

    body = (page.body or "").strip()
    if whole_page_under and len(body) <= whole_page_under:
        return body
    terms = {w.lower() for w in _re.findall(r"[a-z0-9]{4,}", question.lower())}
    scored = []
    for para in _re.split(r"\n\s*\n", page.body or ""):
        text = " ".join(para.split())
        if len(text) < 40:
            continue
        scored.append((sum(1 for t in terms if _mentions(t, text)), len(scored), text))
    if not scored:
        # A page with nothing bearing on the question still gets its own words in — that IS the
        # evidence for UNRELATED, and supplying nothing would return us to judging by the slug.
        return (page.summary or " ".join((page.body or "").split()))[:width]
    # Best-scoring first, then DOCUMENT ORDER among them: a page's own sequence carries the argument,
    # and reordering by score alone hands the model a shuffled version of its reasoning.
    keep = sorted(sorted(scored, key=lambda s: -s[0])[:3], key=lambda s: s[1])
    return "\n\n".join(t for _, _, t in keep)[:width]


def adjudicate_dispute(root: Path, record: dict, llm_fn=None) -> dict | None:
    """Ask the model whether a disputed link is genuinely wrong."""
    from engram import context as _context
    subject = record.get("subject") or {}
    if subject.get("kind") != "context" or not subject.get("id"):
        return None
    if llm_fn is None:
        return {"by": BY_REFINE, "result": "no model — suspicion stands, edge demoted meanwhile"}

    node = next((c for c in _context.all_contexts(root) if c.id == subject["id"]), None)
    if node is None:
        return None
    problem = record.get("problem") or ""
    engram = problem.split("`")[1] if "`" in problem else ""
    if not engram:
        return None

    # The QUESTION, recovered from the record's own template (`context.py`: "is `X` a wrong answer
    # for: <ask>"), so the judge is asked the question directly rather than through the accusation.
    question = problem.split("a wrong answer for:", 1)[-1].strip() if "a wrong answer for:" in problem \
        else problem
    excerpt = _page_excerpt(root, engram, question)
    if not excerpt:
        # 🚨 NO PAGE, NO VERDICT. v1 judged from the slug alone and rubber-stamped the accusation; a
        # missing page is that same state, so it must reach the same place a missing MODEL does —
        # the suspicion stands. Guessing here is what this whole revision exists to stop.
        return {"by": BY_REFINE, "result": f"{engram} unreadable — suspicion stands"}

    verdict = ""
    try:
        # a one-word verdict, the case a short timeout is right for, and the op keeps
        # its budget SMALL so a slow model cannot stall the lane.
        verdict = (llm_fn(VERDICT_PROMPT.format(
            question=question, engram=engram, excerpt=excerpt,
            evidence=record.get("before_context", "")), "dispute") or "").strip().upper()
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("miners", "adjudicating a disputed link", exc)
        return {"by": BY_REFINE, "result": "adjudication failed — suspicion stands"}

    for i in node.interpretations:
        if engram not in (i.disputed or {}):
            continue
        if verdict.startswith("ANSWERS") or verdict.startswith("DENIED"):
            _context.deny(i, engram, by=BY_REFINE)
            _context.save(root, node)
            return {"by": BY_REFINE, "result": f"ANSWERS — {engram} denied (stands until new evidence)"}
        if verdict.startswith("UNRELATED") or verdict.startswith("CONFIRMED"):
            i.disputed[engram]["verdict"] = "confirmed"
            _context.save(root, node)
            return {"by": BY_REFINE, "result": f"UNRELATED — {engram} will not be preferred"}
        if verdict.startswith("UNCLEAR"):
            # An abstention is a RESULT, not a failure: it is recorded so the record drains and the
            # work is not repeated every tick, while the suspicion itself stands and keeps demoting.
            # a model asked to judge will always produce a judgement unless it may decline.
            return {"by": BY_REFINE, "result": f"UNCLEAR — {engram} not settled, suspicion stands"}
    return {"by": BY_REFINE, "result": f"unreadable verdict {verdict[:20]!r} — suspicion stands"}
