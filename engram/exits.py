"""THE EXIT CODES ENGRAM OWNS — declared once, so an error message is readable (` §E`)."""
from __future__ import annotations

from dataclasses import dataclass

#: Success. Named so a caller never writes a bare `0` either.
OK = 0
#: The operation was attempted and did not succeed. ⚠️ Genuinely broad — see the module docstring.
FAILED = 1
#: The CALLER asked for something invalid or incomplete: an unknown kind, a missing argument, a page
#: that does not exist, a destructive action without its confirmation flag.
BAD_REQUEST = 2
#: A precondition is missing, so **nothing was done** — and that is the honest outcome, not a failure.
#: `spec_judge.py` already documents this shape: *"INERT (exit 3), never 0"*, because a gate that
#: cannot reach its model must not narrate itself healthy.
UNAVAILABLE = 3

REFUSALS: frozenset[int] = frozenset({BAD_REQUEST, UNAVAILABLE})


@dataclass(frozen=True)
class Code:
    number: int
    name: str
    meaning: str


CODES: tuple[Code, ...] = (
    Code(OK, "OK", "the command did what it was asked to do"),
    Code(FAILED, "FAILED",
         "the operation was attempted and did not succeed. Broad by admission: 29 sites use it for "
         "plain failures, integrity violations and one refusal — see the module docstring"),
    Code(BAD_REQUEST, "BAD_REQUEST",
         "the caller asked for something invalid or incomplete — an unknown kind, a missing "
         "argument, a page that does not exist, a destructive action without its confirmation"),
    Code(UNAVAILABLE, "UNAVAILABLE",
         "a precondition is missing so NOTHING was done — not configured, not enabled, no transport. "
         "Distinct from FAILED: nothing was attempted, and that is the honest answer"),
)

_BY_NUMBER = {c.number: c for c in CODES}


def get(number: int) -> "Code | None":
    """The declared code, or `None` — never a guess."""
    return _BY_NUMBER.get(number)


def name_for(number: int) -> str:
    """`"UNAVAILABLE"`, or `"UNKNOWN"` for a code we do not own."""
    c = _BY_NUMBER.get(number)
    return c.name if c else "UNKNOWN"


def describe(number: int) -> str:
    """`"3 (UNAVAILABLE — a precondition is missing…)"` · `"9 (UNKNOWN — not an engram code)"`."""
    c = _BY_NUMBER.get(number)
    if c is None:
        return (f"{number} ({name_for(number)} — not an engram code; a child may exit with a signal "
                f"or a tool's own convention)")
    return f"{number} ({name_for(number)} — {c.meaning})"
