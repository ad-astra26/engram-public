"""The Hybrid Logical Clock — the merge order for a chain with more than one writer."""
from __future__ import annotations

from dataclasses import dataclass

#: Zero-padding widths. Keys are compared as STRINGS (they live in the event and in the sort key), so
#: the padding is what makes lexical order agree with numeric order — `"9" > "10"` otherwise, and the
#: timeline would be subtly wrong in a way no test of the clock arithmetic would ever show.
_WALL_DIGITS = 13          # milliseconds since the epoch, good past the year 2286
_COUNTER_DIGITS = 6        # events sharing one millisecond


#: How far ahead of THIS machine's clock an observed reading may be before it is refused.
#: One day: far past any plausible drift or timezone confusion, far short of the years a broken RTC
#: produces. Named rather than inlined, so it is a number a reader can argue with.
MAX_SKEW_MS = 24 * 60 * 60 * 1000


class ClockSkew(RuntimeError):
    """An event's clock reading is implausibly far ahead. Deliberately fatal — see the module note: an
    append-only log cannot be corrected, so this is refused at the door.
    """


@dataclass(frozen=True)
class HLC:
    wall: int              # milliseconds since the epoch, as OBSERVED — never trusted blindly
    counter: int           # ticks within one millisecond, or absorbing a backwards clock


def now_ms() -> int:
    """This machine's wall clock. A seam, so a test can hand the code a broken one."""
    import time
    return int(time.time() * 1000)


def format(h: HLC) -> str:
    """`0001785349459123.000002` — sortable as a plain string, and readable in a log line."""
    return f"{h.wall:0{_WALL_DIGITS}d}.{h.counter:0{_COUNTER_DIGITS}d}"


def parse(s: str | None) -> HLC | None:
    """A key back into a clock. `None` for pre-S0-3 events, which carry no clock at all."""
    if not s:
        return None
    wall, _, counter = s.partition(".")
    return HLC(int(wall), int(counter))


def advance(prev: HLC | None, now: int | None = None) -> HLC:
    """The next key for an event on THIS device."""
    now = now_ms() if now is None else now
    if prev is not None and prev.wall - now > MAX_SKEW_MS:
        raise ClockSkew(
            f"the highest clock observed is {(prev.wall - now) / 3_600_000:.1f} h ahead of this "
            f"machine (limit {MAX_SKEW_MS / 3_600_000:.0f} h). Refusing to append: the log is "
            f"append-only, so a reading parked in the future can never be corrected — every later "
            f"event would have to exceed it. Fix the clock, or the device that wrote it.")
    if prev is None:
        return HLC(now, 0)
    if now > prev.wall:
        return HLC(now, 0)
    return HLC(prev.wall, prev.counter + 1)      # wall stalled or went BACKWARDS — count instead


def highest(keys) -> HLC | None:
    """The greatest key in an iterable of key-strings, ignoring events that carry none."""
    best = None
    for k in keys:
        h = parse(k)
        if h is not None and (best is None or (h.wall, h.counter) > (best.wall, best.counter)):
            best = h
    return best
