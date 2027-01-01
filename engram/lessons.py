"""THE LESSON DETECTOR — deterministic, symbolic, declared."""
from __future__ import annotations

import re

_FENCE = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`[^`]*`")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
#: Lines that are not the agent's own prose: quotes, tables, indented blocks, and any line carrying tool I/O.
_NOT_PROSE_LINE = re.compile(r"^\s*(>|\||    |\t)|\[ran |\[output\]")
#: Quoted words are someone else's — straight, curly, and markdown-italic quotes.
_QUOTED = re.compile(r"\*?\"[^\"\n]{1,400}\"\*?|\*?“[^”\n]{1,400}”\*?|\*'[^'\n]{1,400}'\*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# ⚠️ CASE-INSENSITIVE, and the fixture is what caught it: a sentence opening *"My earlier hypothesis was wrong"*
# carries its first person as a CAPITAL, and the paragraph rule then saw none at all.
_FIRST_PERSON = re.compile(r"\b(I|I'm|I've|I'd|me|my|mine|myself)\b", re.I)
_OWNED_BY_ANOTHER = re.compile(r"\b(yours|your|their|theirs)\b", re.I)

_TOOL_TURN_PREFIXES = ("[ran ", "[output] ")

MARKERS: tuple = (
    ("i-was-wrong",   re.compile(r"\bI (was|got (it|this|that)) wrong\b", re.I), "self"),
    ("my-error",      re.compile(r"\bmy (own )?(mistake|error)s?\b", re.I), "self"),
    ("same-error",    re.compile(r"\bI (made|repeated|hit) (the |this |that )?same (mistake|error|trap)\b"
                                 r"|\bsame (mistake|error) (twice|again|\w+ times)\b", re.I), "para"),
    ("correction",    re.compile(r"\bcorrection to (my|what I)\b|\bmy earlier .{0,30}? was wrong\b"
                                 r"|\bmy (conclusion|claim|reading|assumption|hypothesis|framing|analysis|first \w+) "
                                 r"was (wrong|premature)\b"
                                 r"|\bstrik(e|ing) (it|that|the claim) in place\b", re.I), "para"),
    ("caught-myself", re.compile(r"\bcaught by (my own |a )?(sabotage|control|proof)\b"
                                 r"|\bI (nearly|almost) (shipped|published|recorded)\b", re.I), "para"),
)


def is_prose_turn(text: str) -> bool:
    """Is this turn the agent's own words at all — not a rendered tool call, not an inbound envelope?"""
    from engram import context as _context

    head = (text or "").lstrip()
    return bool(head) and not head.startswith(_TOOL_TURN_PREFIXES) and not head.startswith(_context._NOT_AN_ASK)


def prose(text: str) -> str:
    """The agent's own words: code, ANSI, quoted words and non-prose lines removed."""
    t = _ANSI.sub("", _FENCE.sub(" ", text or ""))
    t = "\n".join(line for line in t.splitlines() if not _NOT_PROSE_LINE.search(line))
    return _QUOTED.sub(" ", _INLINE_CODE.sub(" ", t))


def detect(text: str) -> list[tuple[str, str]]:
    """`(family, sentence)` for each self-assessment the agent voices in its OWN prose. `[]` is the common
    answer.
    """
    out: list[tuple[str, str]] = []
    if not is_prose_turn(text):
        return out
    seen: set[str] = set()
    for para in re.split(r"\n\s*\n", prose(text)):
        para_has_first_person = bool(_FIRST_PERSON.search(para))
        for sentence in _SENTENCE.split(para):
            s = sentence.strip()
            if not s or s in seen:
                continue
            for family, rx, rule in MARKERS:
                if not rx.search(s):
                    continue
                if rule == "para" and not para_has_first_person:
                    continue
                if rule == "own" and _OWNED_BY_ANOTHER.search(s):
                    continue
                out.append((family, s))
                seen.add(s)
                break
    return out


# ── THE NUDGE: remembered at `Stop`, delivered on the next tool call ─────────

MEMO = "lesson_candidates"
#: At most this many nudges per session. A fourth would be arguing, not reminding.
MAX_PER_SESSION = 3

#: the kinds a voiced lesson becomes when the agent saves it.
LESSON_KINDS = ("gotcha", "memory", "fix", "decision")

ANSWER_WINDOW_S = 600

#: per session, the times of its lesson-kind saves (the last 20).
SAVES = "lesson_saves"


def _saved_near(root, session_id: str, at: str) -> bool:
    """Did this session save a lesson-kind page within `ANSWER_WINDOW_S` of `at`, before or after?"""
    from datetime import datetime
    from engram.sync import internal_store as _internal
    try:
        when = datetime.fromisoformat(at)
        times = (_internal.read(root, SAVES) or {}).get(session_id) or []
        return any(abs((datetime.fromisoformat(s) - when).total_seconds()) <= ANSWER_WINDOW_S for s in times)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("lessons", "reading the session's lesson saves", exc, advisory=True)
        return False


def _readable(sentence: str) -> str:
    """The sentence as the author will read it back. ⚠️ `prose()` removes code and quotes to DECIDE, which
    leaves holes and stray emphasis in the text itself — and the quote is the whole nudge: it is what
    the author recognises.
    """
    return " ".join(re.sub(r"\*{1,3}|_{2}", "", sentence).split())


def record(root, session_id: str, turns) -> int:
    """Remember each lesson voiced in `turns`, ONCE, keyed by the sentence's hash. Returns how many are
    new.
    """
    import hashlib
    from datetime import datetime

    from engram import secrets as _secrets
    from engram.sync import internal_store as _internal

    rec = _internal.read(root, MEMO) or {}
    mine = dict(rec.get(session_id) or {})
    added = 0
    for text in turns or ():
        for family, sentence in detect(text):
            key = hashlib.sha256(sentence.encode("utf-8")).hexdigest()[:16]
            if key in mine:
                continue
            mine[key] = {"family": family, "sentence": _secrets.redact(_readable(sentence))[0][:400],
                         "at": datetime.now().isoformat(timespec="seconds"), "offered": False}
            added += 1
    if added:
        rec[session_id] = mine
        _internal.write(root, MEMO, rec)
    return added


def notice(root, session_id: str) -> str:
    """The nudge for ONE pending lesson, or `""`. Model-only — the caller emits it as `additionalContext`."""
    from engram.sync import internal_store as _internal

    rec = _internal.read(root, MEMO) or {}
    mine = dict(rec.get(session_id) or {})
    if not mine:
        return ""
    if sum(1 for c in mine.values() if c.get("offered")) >= MAX_PER_SESSION:
        return ""
    pending = [(k, c) for k, c in sorted(mine.items(), key=lambda kv: kv[1].get("at", ""))
               if not c.get("offered") and not c.get("saved")
               and not _saved_near(root, session_id, c.get("at", ""))]
    if not pending:
        return ""
    key, cand = pending[0]
    mine[key] = {**cand, "offered": True}
    rec[session_id] = mine
    try:
        _internal.write(root, MEMO, rec)
    except Exception as exc:               # a memo that cannot be written must not repeat the nudge
        from engram import logs as _logs
        _logs.swallowed("lessons", "remembering an offered lesson", exc, advisory=True)
        return ""
    try:
        from engram import telemetry as _telemetry
        from engram.store import Store as _Store
        _telemetry.record(_Store(root), "lesson", {"phase": "offered", "family": cand.get("family", "")})
    except Exception as exc:               # silent-ok: a missing counter costs the measurement, never the nudge
        from engram import logs as _logs
        _logs.swallowed("lessons", "counting an offered lesson", exc, advisory=True)
    return ("\U0001f9e0 engram · you said this a moment ago, and it is not saved yet:\n"
            f"   \u201c{cand.get('sentence', '')}\u201d\n"
            # ⛔ The slot rule is NOT restated here: `schema.SLOT_READ_BOUNDARY` is its one home and
            # `engram_save`'s own description carries it. A paraphrase would be the second
            # home that goes stale first — and every word costs, on a hook that fires all day.
            "   engram_save(kind=\"gotcha\", slots={\"trap\": …, \"tell\": …, \"fix\": …, \"evidence\": …})"
            " — or ignore it, if it is not reusable.")


def undelivered(root, session_id: str) -> int:
    """How many voiced lessons this session never got handed back."""
    from engram.sync import internal_store as _internal

    try:
        mine = (_internal.read(root, MEMO) or {}).get(session_id) or {}
        return sum(1 for c in mine.values() if not c.get("offered") and not c.get("saved")
                   and not _saved_near(root, session_id, c.get("at", "")))
    except Exception as exc:               # a count may never break the ask it rides on
        from engram import logs as _logs
        _logs.swallowed("lessons", "counting undelivered lessons", exc, advisory=True)
        return 0


# ── THE COUNT: did the nudge lead to a page? (under 1 in 10 and the channel is re-examined) ──


def note_saved(root, path, session_id: str = "") -> str:
    """A page was just written by a session that has been nudged. Record what is TRUE about the pair."""
    try:
        from engram import authoring as _authoring
        from engram import telemetry as _telemetry
        from engram.store import Store as _Store, parse_page as _parse_page
        from engram.sync import internal_store as _internal

        from engram import session as _session
        sid = session_id or _session.current(root) or ""
        page = _parse_page(path)
        if sid and page.kind in LESSON_KINDS:
            from datetime import datetime as _dt
            _internal.update(root, SAVES, lambda r: {**r, sid: ((r.get(sid) or []) +
                                                               [_dt.now().isoformat(timespec="seconds")])[-20:]})
        rec = _internal.read(root, MEMO) or {}
        mine = dict(rec.get(sid) or {})
        if not mine:
            return ""                       # this session was never nudged: nothing to say about it
        offers = sum(1 for c in mine.values() if c.get("offered"))

        best_key, best_score, floor = "", 0.0, 0.0
        answered: dict = {}
        for key, cand in mine.items():
            if cand.get("saved"):
                continue
            score, this_floor = _authoring.covers(str(cand.get("sentence") or ""),
                                                  page.summary, page.body[:1000])
            if score >= this_floor:
                answered[key] = {**cand, "saved": page.name}
            if cand.get("offered") and score >= best_score:
                best_key, best_score, floor = key, score, this_floor
        linked = bool(best_key) and best_score >= floor

        if answered:
            mine.update(answered)
            rec[sid] = mine
            _internal.write(root, MEMO, rec)
        _telemetry.record(_Store(root), "lesson", {
            "phase": "saved", "page": page.name, "kind": page.kind,
            "offers": offers, "linked": linked,
            "covers": round(best_score, 3), "floor": floor,
            # answered by SEQUENCE, recorded beside `linked` and never folded into it.
            "answered_by": ("covers" if linked else "sequence" if page.kind in LESSON_KINDS else ""),
            "family": mine[best_key].get("family", "") if best_key else ""})
        return page.name if linked else ""
    except Exception as exc:               # a counter may never break the write it is counting
        from engram import logs as _logs
        _logs.swallowed("lessons", "counting a lesson that was saved", exc, advisory=True)
        return ""
