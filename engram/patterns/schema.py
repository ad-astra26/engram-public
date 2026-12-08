"""THE PATTERN TYPE REGISTRY — declarative, and in its OWN file."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PatternType:
    """One pattern type. Everything about its power is declared here, never inferred at a call site."""

    name: str
    guard: tuple[str, ...]
    outcome: str
    #: stage-bound power, declared PER TYPE, so a type that must never decide cannot, whatever
    #: its evidence. This is what makes a wrong pattern survivable.
    may_shortcut: bool
    purpose: str


#: The five. ✂️ `bridge` was CUT — Claude's own sixth proposal — because *"these N phrasings mean the
#: same need"* is exactly what a context node already is, so it would have been a second home for a
#: fact the context store holds.
_TYPES: tuple[PatternType, ...] = (
    PatternType(
        name="path", guard=("ask_signature",), outcome="engram", may_shortcut=True,
        purpose="this shape of question lands on this engram",
    ),
    PatternType(
        name="command", guard=("command_node",), outcome="engram", may_shortcut=True,
        purpose="this operation has a canonical wording, and an engram that knows it",
    ),
    PatternType(
        name="sequence", guard=("command_signature",), outcome="operation", may_shortcut=False,
        purpose="after this operation, that one usually follows — a SUGGESTION",
    ),
    # `remedy` was RETIRED, not wired: the post-failure surface offers the pages that quote the real error.
    PatternType(
        name="negative", guard=("context_signature",), outcome="silence", may_shortcut=True,
        purpose="this shape of ask has repeatedly produced nothing — stay silent FAST",
    ),
)

TYPES: dict[str, PatternType] = {t.name: t for t in _TYPES}

#: `sequence` ADVISES; it can never answer.: *"no — it advises, it cannot answer."* Declared
#: here rather than checked at the call site, so the restriction cannot be forgotten by a new caller.
assert TYPES["sequence"].may_shortcut is False, "a `sequence` may never shortcut — it suggests"


def get(name: str) -> PatternType:
    """The type, or a loud failure. An unknown type is a wiring fault, never a silent skip."""
    try:
        return TYPES[name]
    except KeyError:
        raise KeyError(f"unknown pattern type {name!r}; known: {sorted(TYPES)}") from None


def guard_fields(name: str) -> tuple[str, ...]:
    return get(name).guard


def may_shortcut(name: str) -> bool:
    return get(name).may_shortcut
