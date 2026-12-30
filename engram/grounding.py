"""THE GROUNDING CHECK — one definition, used everywhere a model proposes text."""
from __future__ import annotations

import re

#: The token shape. `.` and `-` are INSIDE the class on purpose — `twitterapi.io`, `docs_audit.py`,
#: `fail-safe` and `t2/t3-specific` are single distinctive terms and splitting them destroys exactly
#: the evidence grounding is looking for. Trailing punctuation is stripped afterwards (see `terms`).
WORD = re.compile(r"[a-z0-9][a-z0-9_./-]{3,}")

FLOOR = 0.5

STOPWORDS = frozenset("""
what where when which how does what's wheres hows why should must there this that these those
find look need know reach used using with from into your the and for are can did
will would could been have has was were they them their than then also very just only
more most some such onto upon about
""".split())


def terms(text: str) -> set[str]:
    """The distinctive terms of `text` — lowercased, stopworded, trailing punctuation stripped."""
    out: set[str] = set()
    for word in WORD.findall((text or "").lower()):
        word = word.rstrip("./-")
        if len(word) > 3 and word not in STOPWORDS:
            out.add(word)
    return out


def score(claim: str, source: str) -> float:
    """Share of `claim`'s distinctive terms that already appear in `source`. 0.0 if it has none."""
    wanted = terms(claim)
    if not wanted:
        return 0.0
    return len(wanted & terms(source)) / len(wanted)


def is_grounded(claim: str, source: str, floor: float = FLOOR) -> bool:
    """Does `claim` clear the floor against `source`? The one question every caller asks."""
    return score(claim, source) >= floor
