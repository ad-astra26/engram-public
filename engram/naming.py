"""The ONE definition of a generated page name."""
from __future__ import annotations

import re

#: Default bound on a generated name. Names are user-visible in advisor cards and each one inflates a
#: card's fixed token overhead, which is what forced the card's token budget up from 40 to 60 tokens.
MAX_NAME_LEN = 48

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slug(text: str, *, max_len: int = MAX_NAME_LEN, max_words: int | None = None,
         fallback: str = "untitled") -> str:
    """A readable, linkable page name derived from `text`."""
    words = [w for w in _NON_ALNUM.sub("-", str(text).lower()).split("-") if w]

    collapsed: list[str] = []
    for word in words:
        if not collapsed or collapsed[-1] != word:
            collapsed.append(word)
    if not collapsed:
        return fallback

    if max_words is not None:
        collapsed = collapsed[:max_words]

    # Take whole words while they fit. `+ 1` accounts for the joining hyphen.
    out: list[str] = []
    used = 0
    for word in collapsed:
        cost = len(word) + (1 if out else 0)
        if used + cost > max_len:
            break
        out.append(word)
        used += cost

    if out:
        return "-".join(out)

    return collapsed[0][:max_len].rstrip("-") or fallback


def page_name(*parts: str, suffix: str = "", max_len: int = MAX_NAME_LEN,
              max_words: int | None = None, fallback: str = "untitled") -> str:
    """Compose a page name from ordered `parts` and bound **the composed result**."""
    tail = f"-{slug(suffix, max_len=max_len, fallback='')}" if suffix else ""
    budget = max_len - len(tail)

    out = ""
    for part in parts:
        piece = slug(part, max_len=max(0, budget - len(out) - (1 if out else 0)),
                     max_words=max_words, fallback="")
        if not piece:
            continue                    # no room left, or this part carries no usable token
        out = f"{out}-{piece}" if out else piece

    return f"{out}{tail}".strip("-") or f"{fallback}{tail}".strip("-") or fallback


_FILLER = re.compile(r"^\W*(hello|hi|hey|good\s+(morning|evening)|thanks?|thank\s+you|ok(ay)?|yes|"
                     r"no|please|let[´'`s]*s?\b|continue|carry\s+on|go\s+ahead|proceed)\b", re.I)


def is_filler(text: str) -> bool:
    """Whether `text` opens with a greeting or an acknowledgement rather than a subject."""
    return bool(_FILLER.match((text or "").strip()))


_MARKUP_ASK = re.compile(r"^\s*(<[a-z][a-z-]*>|<task-notification|<local-command|<system-reminder|\{)")

def is_meaningful_ask(ask: str) -> bool:
    """Whether an `ask` is a QUESTION rather than captured markup. The ONE definition."""
    a = (ask or "").strip()
    return bool(a) and not _MARKUP_ASK.match(a)


#: words ending in `.` that do not end a sentence.
_ABBREVIATIONS = frozenset({"e.g.", "i.e.", "etc.", "vs.", "cf.", "approx.", "fig.", "no.", "al.", "mr.", "ms.", "dr."})
#: Characters that may close a sentence after its `.`/`!`/`?` — a quote, a bracket, emphasis.
_CLOSERS = "\"'”’)]*_"


def first_sentence(text: str) -> str:
    """The COMPLETE first sentence of `text` (whitespace collapsed), or the whole text when it has no
    sentence end.
    """
    t = " ".join(str(text or "").split())
    in_code = False
    for i, ch in enumerate(t):
        if ch == "`":
            in_code = not in_code
            continue
        if in_code or ch not in ".!?":
            continue
        j = i + 1
        while j < len(t) and t[j] in _CLOSERS:
            j += 1
        if j < len(t) and not t[j].isspace():
            continue                                  # `v1.2`, `a.b` — the dot is inside a word
        if ch == "." and t[:i + 1].rsplit(" ", 1)[-1].lower() in _ABBREVIATIONS:
            continue
        return t[:j]
    return t


#: the longest label a surface shows whole; and where a long summary may end early: a declared clause end.
LABEL_MAX = 160
_CLAUSE_END = re.compile(r": | — | – |; ")


def label(summary: str) -> tuple[str, bool]:
    """`(label, title_owed)` — what every surface shows for a page, COMPLETE."""
    s = " ".join(str(summary or "").split())
    if len(s) <= LABEL_MAX:
        return s, False
    best = ""
    for m in _CLAUSE_END.finditer(s):
        head = s[:m.start()].rstrip()
        if len(head) > LABEL_MAX:
            break
        if head.count("`") % 2 == 0 and len(head.split()) >= 5:
            best = head
    return (best, False) if best else (s, True)
