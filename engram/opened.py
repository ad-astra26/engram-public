"""An OPENED page — what `ask` answers when it is given an ADDRESS instead of a question."""
from __future__ import annotations

import json
import re
import textwrap
from collections import Counter, deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterator

from engram import naming

#: How an answer to an address begins — one home: `cli.cmd_ask` prints the answer as it is, and the tool door
#: (`mcp_server._ask_text`) passes an answer that begins with one of these through whole, where a searched answer is
#: filtered down to its citation lines.
OPENED_LEAD = "opened [["
NOT_OPENED_LEAD = "not opened [["

#: How the line that gives the address of the rest begins. A reader (and a proof) finds the next address by it.
REST_LEAD = "… the rest"

#: A value QUOTED in the line that stands for an item is text on ONE line of at most this many characters. A longer
#: one, or one of several lines, is named with its size — a quoted value is whole or it is not quoted ( item 14).
QUOTED_UP_TO = 200
DESCRIBED_UP_TO = 4_000_000
#: rule 6 — the most characters each of these lines spends in engram's OWN words, tested on the real output.
#: What a line quotes — a value, a heading, an address — is outside it: a line stays short by NAMING what is long,
#: never by cutting it.
NAMED_OWN_WORDS = 240       # the line that stands for an item not printed
REST_OWN_WORDS = 110        # the line with the address of the rest — of a listing, or of a large item
SECTION_OWN_WORDS = 100
ADDRESS_FORMS = (
    ("name", "that page; nothing is searched. Over {budget} characters it opens as its head and one line per section"),
    ("name#section", "one section — by its heading, or how the heading begins"),
    ("name#section@N", "the listing of that section from its item N on"),
    ("name#section@N:C", "item N itself, from its character C (@N:1 is its start)"),
    ("name#@N", "the page's head, from its item N on"),
)
END_SHOWN_OVER = 5
#: The name of an input's field, or of a tool, as a line shows it: a plain word. Anything else is not shown.
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,80}")

PAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

_SECTION_AND_ITEM = re.compile(r"(.*?)(?:@(\d+)(?::(\d+))?)?", re.S)
_ENTRY = re.compile(r"(?:[-*+]|\d+[.)])\s")          # a list entry, at the start of a line
_FENCE = ("```", "~~~")


@dataclass(frozen=True)
class Address:
    page: str
    #: `None` — the page itself · `""` — its head · otherwise a heading, or the start of one.
    section: "str | None" = None
    #: `0` — from the start · `N` — the LISTING from item N on, in which an item over the budget is named in one line
    #: ( item 17: `@N` never gives a part of an item).
    item: int = 0
    #: `0` — a listing · `C` — item N ITSELF, from its character C on: one part of it. `@N:1` is an item's own address.
    char: int = 0


def asking(budget: int) -> str:
    """What `engram ask --help` says a QUERY is — a question, or one of `ADDRESS_FORMS`, one line a form —
    for a reader whose answers hold `budget` characters.
    """
    rows = [("a question", "the most relevant pages: [[name]] and one line each")]
    rows += [(form, gives.format(budget=f"{budget:,}")) for form, gives in ADDRESS_FORMS]
    wide = max(len(form) for form, _gives in rows) + 4
    out = ["QUERY is a question or an address."]
    for form, gives in rows:
        lines = textwrap.wrap(gives, width=78 - wide) or [""]
        out.append("  " + form.ljust(wide - 2) + lines[0])
        out += [" " * wide + more for more in lines[1:]]
    out += ["An answer is never cut. What it does not print it names in one line that says",
            "what it is and how large, and ends with the command that opens it."]
    return "\n".join(out)


def parse(query: str) -> "Address | None":
    """`query` as an address, or `None` when it is a question. Whether the page EXISTS is the caller's to
    ask.
    """
    text = query.strip()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2].strip()
    name, sep, rest = text.partition("#")
    if not PAGE_NAME.fullmatch(name):
        return None
    if not sep:
        return Address(name)
    m = _SECTION_AND_ITEM.fullmatch(rest)
    section, item, char = m.group(1).strip(), int(m.group(2) or 0), int(m.group(3) or 0)
    return Address(name, section, item, char) if (section or item) else Address(name)


@dataclass(frozen=True)
class Span:
    """One part of a page, as a stretch of its file."""
    title: str                 # "" the head: the frontmatter and the text before the first section
    start: int                 # byte offsets
    end: int
    chars: int                 # the characters it holds · -1 for a raw section, which is not read to find this out
    raw: bool = False
    #: Its name in an ADDRESS — the heading as `_spelled` spells it, and UNIQUE within the page (`_named`).
    slug: str = ""


def spans(path: Path, kind: str) -> "list[Span]":
    """The parts of a page — its head first, then each section — found in ONE pass over its lines."""
    size = path.stat().st_size
    from engram import frames
    raw_marker = frames.RAW_SECTION.get(kind, ("",))[0].encode("utf-8")
    out: list[Span] = []
    title, start, offset, chars = "", 0, 0, 0
    front = fence = False
    with path.open("rb") as fh:
        for i, line in enumerate(fh):
            bare = line.rstrip(b"\r\n")
            if i == 0 and bare == b"---":
                front = True
            elif front:
                front = bare != b"---"
            elif bare.startswith((b"```", b"~~~")):
                fence = not fence
            elif not fence and bare.startswith(b"## "):
                out.append(Span(title, start, offset, chars))
                title, start, chars = bare[3:].decode("utf-8", "replace").strip(), offset, 0
                if raw_marker and bare == raw_marker:
                    out.append(Span(title, start, size, -1, raw=True))
                    return _named(out)
            offset += len(line)
            chars += len(line.decode("utf-8", "replace"))
    out.append(Span(title, start, offset, chars))
    return _named(out)


def _named(parts: "list[Span]") -> "list[Span]":
    """Each section given its name in an address — UNIQUE within the page, so every address printed opens
    ONE section.
    """
    bases = [_spelled(s.title) if i else "" for i, s in enumerate(parts)]
    times = Counter(bases)
    taken = {b for b in bases if times[b] == 1}
    seen: Counter = Counter()
    out = []
    for span, base in zip(parts, bases):
        slug = base
        while times[base] > 1:
            seen[base] += 1
            slug = f"{base}-{seen[base]}"
            if slug not in taken:                   # `## Fixed 1` may already be a heading of its own
                taken.add(slug)
                break
        out.append(replace(span, slug=slug))
    return out


def _lines(path: Path, span: Span, read: "list[int]") -> "Iterator[str]":
    """The lines of one span, streamed — a section is never held as one string to be split."""
    with path.open("rb") as fh:
        fh.seek(span.start)
        left = span.end - span.start
        while left > 0:
            line = fh.readline()
            if not line:
                break
            left -= len(line)
            read[0] += len(line)
            yield line.decode("utf-8", "replace")


class _Cuts:
    """Where the PARTS of a large item end ( item 13) — fed the item's line ends, in order."""

    def __init__(self, start: int, budget: int):
        self.start, self.budget = start, budget
        self.last = start                           # the last line end within the part being filled
        self.first = 0                              # where the FIRST part ends · 0: the item ends inside it
        self.count = 1                              # the parts, from `start` to where the item has got to

    def reach(self, end: int, line_end: bool) -> None:
        """The item now reaches character `end` — which is the end of a line when `line_end`."""
        while end - self.start > self.budget:
            cut = self.last if self.last - self.start >= self.budget // 2 else self.start + self.budget
            self.first = self.first or cut
            self.start, self.count = cut, self.count + 1
        if line_end:
            self.last = end


@dataclass
class _Item:
    chars: int
    #: The item whole, while it is within the budget — `None` beyond it. For the item ASKED FOR by its own address:
    #: the PART asked for, which is characters `lo`+1 … `hi` of it, with `after` more parts behind it.
    text: "str | None"
    parts: int = 1                                  # how many answers it opens in
    lo: int = 0
    hi: int = 0
    after: int = 0
    inside: bool = False                            # the part ends inside a line
    #: For an item over the budget that a listing may name: its lines, to be DESCRIBED (`_what`) — `None` when it is
    #: larger than `DESCRIBED_UP_TO`, or was read only to be passed.
    held: "list[str] | None" = None
    lead: "tuple[str, ...]" = ()
    tail: int = 0
    field: bool = False                             # it is a field of the frontmatter


class _Reading:
    """One item as it is read: its length, its text while that is within the budget, and where its parts
    end.
    """

    def __init__(self, budget: int, lo: "int | None", keep: int = 0):
        self.budget, self.lo, self.n = budget, lo, 0
        self.keep = max(keep, budget)               # how much of an item read in passing is held: see `_reading`
        self.lead: "list[str]" = []
        self.seen = 0
        self.field = False
        self.buf: "list[str] | None" = []
        self.whole = _Cuts(0, budget)
        self.mine = _Cuts(lo, budget) if lo is not None else None
        self.starts: "deque[int]" = deque()         # the line starts within one budget of where the item has got to

    def add(self, line: str) -> None:
        before, self.n = self.n, self.n + len(line)
        ends = line.endswith("\n")
        self.whole.reach(self.n, ends)
        self.starts.append(before)
        while self.starts and self.n - self.starts[0] > self.budget:
            self.starts.popleft()
        self.seen += 1
        if self.seen <= 4 and len(line) <= 400:
            self.lead.append(line)
        if self.mine is None:
            if self.buf is not None:
                self.buf.append(line)
                if self.n > self.keep:
                    self.buf = None
        elif self.n > self.lo:
            if before < self.lo + self.budget:
                self.buf.append(line[max(self.lo - before, 0): self.lo + self.budget - before])
            self.mine.reach(self.n, ends)

    def tail(self) -> int:
        """Where the item's last answer's worth begins — see `_Item.tail`."""
        if self.starts and self.n - self.starts[0] >= self.budget // 2:
            return self.starts[0]
        return max(self.n - self.budget, 0)

    def item(self) -> _Item:
        if self.mine is None:
            fits = self.n <= self.budget
            return _Item(self.n, "".join(self.buf) if fits else None, self.whole.count,
                         held=None if fits else self.buf, lead=tuple(self.lead), field=self.field, tail=self.tail())
        hi = self.mine.first or self.n
        text = "".join(self.buf)[: max(hi - self.lo, 0)]
        return _Item(self.n, text, self.whole.count, self.lo, hi, self.mine.count - 1,
                     inside=hi < self.n and not text.endswith("\n"))


def _reading(number: int, budget: int, asked: "tuple[int, int, int]") -> _Reading:
    """The reader of item `number`. `asked` is `(the item a CHARACTER was asked of, or 0 · that character,
    counted from 0 · the item the answer starts from)`. The item a character was asked of keeps one part
    of itself. An item at or after the one the answer starts from may be NAMED in a listing, so it is
    held to be described, up to `DESCRIBED_UP_TO`; an item before it is only passed, and nothing of it
    is held.
    """
    if asked[0] == number:
        return _Reading(budget, asked[1])
    return _Reading(budget, None, keep=DESCRIBED_UP_TO if number >= asked[2] else 0)


def _turns(lines: "Iterator[str]", begins, *, budget: int, asked: "tuple[int, int, int]" = (0, 0, 1)) -> "Iterator[_Item]":
    """The TURNS of a raw section, in order — the item of a raw section ( item 10)."""
    number, begun = 1, False
    r = _reading(number, budget, asked)
    for physical in lines:
        for line in physical.splitlines(keepends=True):
            if begins(line.rstrip("\r\n")):
                if begun:
                    yield r.item()
                    number += 1
                    r = _reading(number, budget, asked)
                begun = True
            r.add(line)
    if r.n:
        yield r.item()


def _items(lines: "Iterator[str]", *, head: bool, budget: int, asked: "tuple[int, int, int]" = (0, 0, 1)) -> "Iterator[_Item]":
    """The ITEMS of a span, in order."""
    number, has_text = 1, False
    r = _reading(number, budget, asked)
    front = fence = blank = False
    for index, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        starts, is_text, blank_after = False, True, False
        if head and index == 0 and bare == "---":
            front, is_text = True, False               # the frontmatter's opening line belongs to its first field
            r.field = True
        elif front:
            if bare == "---":
                front, blank_after = False, True       # …its closing line to the last; what follows begins anew
            else:
                starts = bool(bare) and not bare[0].isspace()
        elif fence:
            fence = not bare.startswith(_FENCE)
        elif bare.startswith(_FENCE):
            starts, fence = blank, True
        elif not bare.strip():
            is_text, blank_after = False, True
        elif bare.startswith("#"):
            starts, is_text = True, False              # a heading begins an item and waits for the text it introduces
        else:
            starts = blank or bool(_ENTRY.match(bare))
        if starts and has_text:
            yield r.item()
            number, has_text = number + 1, False
            r = _reading(number, budget, asked)
            r.field = front
        r.add(line)
        has_text = has_text or is_text
        blank = blank_after
    if r.n:
        yield r.item()


@dataclass
class _Part:
    pieces: "list[str]"                         # what is printed, in order: items, each whole, and one line for each
    #                                             item that is itself over the budget
    chars: int = 0                              # the characters of the page among them
    first: int = 0                              # the first and the last item printed or named · 0: none
    last: int = 0
    named: int = 0                              # how many were named in one line instead of printed
    rest: int = 0                               # the first item not reached, when there is one
    count: int = 0                              # the items seen — all of them only when `ended`
    ended: bool = False
    piece: "_Item | None" = None                # the answer is ONE part of this large item, and nothing else
    passed: int = 0                             # the characters of the section BEFORE the item the listing stopped at


def _part(items: "Iterator[_Item]", start: int, piece: bool, budget: int, named_line) -> _Part:
    """Items from `start` on, each whole, while they fit `budget` ( items 10, 11, 13, 17)."""
    p = _Part(pieces=[])
    total = running = 0
    for i, item in enumerate(items, 1):
        p.count = i
        p.passed, running = running, running + item.chars
        if i < start:
            continue
        if p.piece is not None:
            p.rest = i                              # after the last part of a large item: the item that follows it
            break
        if piece and i == start:
            p.piece, p.first, p.last, p.chars = item, i, i, len(item.text or "")
            p.pieces.append(item.text or "")
            continue
        n, text, itself = item.chars, item.text, False
        if n > budget:
            text, n, itself = named_line(i, item), 0, True
        if total + (len(text) if itself else n) > budget:
            p.rest = i
            break
        total += len(text) if itself else 0
        p.named += itself
        p.pieces.append(text or "")
        total += n
        p.chars += n
        p.first, p.last = p.first or i, i
    else:
        p.ended = True
    return p


def _quoted(value: str) -> str:
    """`value`, whole, as inline code. Text out of a page is QUOTED DATA in engram's own line, never a live
    link or an order to the reader: `digest._defang` turns a wikilink into `⟦…⟧` and leaves no run of
    backticks, so a span opened with two cannot be closed from inside.
    """
    from engram.digest import _defang
    value = _defang(value)
    return f"`` {value} ``" if "`" in value else f"`{value}`"


def _begins(lines: "list[str] | tuple[str, ...]") -> str:
    """How an item begins — its first line with text in it, when that is short enough to quote whole. Where
    it is not, the item's SHAPE: how many of its lines hold text ( item 20) — engram's own words,
    nothing quoted, so a line never says nothing of an item it could have counted.
    """
    first = next((ln.strip() for ln in lines[:40] if ln.strip()), "")
    if first and len(first) <= QUOTED_UP_TO:
        return f"begins: {_quoted(first)}"
    count = sum(1 for ln in lines if ln.strip())
    return f"{count:,} line" + ("" if count == 1 else "s") if count else ""


def _tool_said(text: str) -> "list[str]":
    """What a tool's turn ran and how much came back: the fields of its input under their own names and in
    their order — a value that is text on one line of at most `QUOTED_UP_TO` characters whole, a longer
    one by its name and size, anything that is not text or is empty not at all — then the size of its
    output. There is no list of tools.
    """
    from engram import frames
    said: "list[str]" = []
    m = frames.TOOL_INPUT.search(text)                  # as `frames.parse_page` reads it: a fence inside a turn is the writer's own
    fields: dict = {}
    if m:
        try:
            fields = json.loads(m.group(1))
        except ValueError:                              # silent-ok: an input that does not parse is not described; the tool and the output's size still are
            fields = {}
    for key, value in (fields.items() if isinstance(fields, dict) else ()):
        if not (isinstance(value, str) and value and _PLAIN_NAME.fullmatch(str(key))):
            continue
        if len(value) <= QUOTED_UP_TO and len(value.splitlines()) == 1 and not value.endswith(("\n", "\r")):
            said.append(f"{key}: {_quoted(value)}")
        else:
            lines = len(value.splitlines())
            said.append(f"{key} ({len(value):,} chars" + (f", {lines:,} lines" if lines > 1 else "") + ")")
    _before, marker, out = text[m.end() if m else 0:].partition("**output**")
    if marker:
        out = out.strip()
        out = out[4:] if out.startswith("```\n") else out
        out = out[:-4] if out.endswith("\n```") else out
        said.append(f"output: {len(out):,} chars")
    return said


def _what(item: _Item, span: Span, kind: str) -> str:
    """What an item too large to print IS, for the line that stands for it ( items 14, 20) — `""` only for
    an item too large to hold. A TURN: who spoke; a tool's turn by its tool, where the page records it,
    and `_tool_said`; any other by how it begins. A frontmatter FIELD: its name, and how many entries
    when it holds a list. Anything else: how it begins — and where its first line is too long to quote,
    how many lines it holds (`_begins`). Nothing quoted is cut: a value is whole, or it is named with
    its size.
    """
    held = item.held
    if span.raw:
        from engram import frames
        heads = [frames.turn_head(kind, ln.rstrip("\r\n")) for ln in item.lead]
        at = next((i for i, h in enumerate(heads) if h), None)
        if at is None:
            return _begins(held or ())
        role, tool = heads[at]
        said = [role + (f" {tool}" if tool and _PLAIN_NAME.fullmatch(tool) else "")]
        if held is None:
            return said[0]
        if role == "tool":
            said += _tool_said("".join(held))
        else:
            begins = _begins([re.sub(r"^>\s?", "", ln) for ln in held[at + 1:]])
            said += [begins] if begins else []
        return " · ".join(said)
    if held is None:
        return ""
    if item.field:
        from engram import store as _store
        name, _, value = next((ln for ln in held if ln.strip() != "---"), "").partition(":")
        if not _PLAIN_NAME.fullmatch(name.strip()):
            return ""
        entries = len(_store._parse_list(value)) if value.strip().startswith("[") else 0
        return f"the field {name.strip()}" + (f": {entries:,} entries" if entries else "")
    return _begins(held[1:] if span.title and held and held[0].startswith("## ") else held)


def _spelled(title: str) -> str:
    """A heading as an address spells it — by `naming.slug`, the ONE slugifier: lower case, its words
    joined by, its marks dropped. So an address needs no quoting in any shell, and `#What is owed`,
    `#what-is-owed` and `#WHAT IS` all name the same section.
    """
    return naming.slug(title, max_len=200)


def _address(name: str, span: Span, item: int = 0, char: int = 0) -> str:
    return f"{name}#{span.slug}" + (f"@{item}" if item else "") + (f":{char}" if item and char else "")


def _find(sections: "list[Span]", wanted: str) -> "list[Span]":
    """The sections `wanted` names: the one whose heading it IS, else every one whose heading it begins."""
    w = _spelled(wanted)
    return [s for s in sections if s.slug == w] or [s for s in sections if s.slug.startswith(w)]


def _about(size: int, budget: int) -> str:
    """`size` as a number of answers OF TEXT — what a reader pays in ( items 15, 18). It counts what is
    behind the line, not the walk: a walk ends its answers where items end, and names an item too large
    to print in one line — so it is shorter, and the line says what its number is a number of.
    """
    return f"about {-(-size // budget):,} answer" + ("" if size <= budget else "s") + " of text"


def link_lines(name: str, sections: "list[Span]", budget: int) -> str:
    """One line a section: its heading, how much it holds — and about how many answers, when more than one
    — and the address that opens it.
    """
    out = []
    for s in sections:
        size = s.end - s.start if s.raw else s.chars
        much = (f"the turns, verbatim · {size:,} bytes" if s.raw else f"{size:,} chars") + (f", {_about(size, budget)}" if size > budget else "")
        out.append(f"- ## {s.title} · {much} — engram ask \"{_address(name, s)}\"\n")
    return "".join(out)


def _walked(path: Path, name: str, span: Span, addr: Address, budget: int, kind: str) -> "tuple[_Part, str, int]":
    """The items of `span` from the one `addr` asks for, what is printed for them — each whole, one line
    for an item too large to print, or ONE part of such an item when it is the one asked for; then the
    address of the rest — and the bytes read to do it.
    """
    here, unit = _address(name, span), _unit(span)

    def named_line(i: int, item: _Item) -> str:
        what = _what(item, span, kind)
        return (f"… {unit} {i}, not printed here — " + (f"{what} — " if what else "")
                + f"{item.chars:,} chars, opens in {item.parts} answers: "
                f"engram ask \"{here}@{i}:1\""
                + (f" · its end: engram ask \"{here}@{i}:{item.tail + 1}\"" if item.parts > END_SHOWN_OVER else "") + "\n")

    read = [0]
    before = [0, 0]                     # the bytes read when the item before the current one, and the current one, were whole

    def marked(items: "Iterator[_Item]") -> "Iterator[_Item]":
        for item in items:
            before[0], before[1] = before[1], read[0]
            yield item

    lines = _lines(path, span, read)
    asked = (addr.item if addr.char else 0, max(addr.char - 1, 0), addr.item or 1)
    if span.raw:
        from engram import frames
        items = _turns(lines, frames.RAW_SECTION[kind][1].match, budget=budget, asked=asked)
    else:
        items = _items(lines, head=not span.title, budget=budget, asked=asked)
    p = _part(marked(items), addr.item or 1, bool(addr.item and addr.char), budget, named_line)
    body = "".join(p.pieces)
    if body and not body.endswith("\n"):
        body += "\n"
    piece = p.piece
    if piece is not None and piece.hi < piece.chars:
        body += (f"{REST_LEAD} of {unit} {p.first}, from character {piece.hi + 1:,} — {piece.chars - piece.hi:,} chars, "
                 f"{piece.after} answer{'' if piece.after == 1 else 's'}: engram ask \"{here}@{p.first}:{piece.hi + 1}\"\n")
    elif p.rest:
        if span.raw:                    # not read ahead: what is left is the section's bytes less those read to get here
            much = _about(max(span.end - span.start - before[0], 1), budget)
        else:
            left = span.chars - p.passed
            much = f"{left:,} chars, " + ("1 answer" if left <= budget else _about(left, budget))
        body += f"{REST_LEAD}, from {unit} {p.rest} — {much}: engram ask \"{here}@{p.rest}\"\n"
    return p, body, read[0]


def _unit(span: Span) -> str:
    """What a span is walked in: the turns of a raw section, the items of any other."""
    return "turn" if span.raw else "item"


def _said(p: _Part, what: str, unit: str) -> str:
    """Which items of `what` an answer holds — so a reader knows it is a part, and of what."""
    if p.piece is not None:
        return (f"{unit} {p.first}, characters {p.piece.lo + 1:,}–{p.piece.hi:,} of {p.piece.chars:,}"
                + (" — the part ends inside a line" if p.piece.inside else ""))
    said = (f"{unit} {p.first}" if p.first == p.last else f"{unit}s {p.first}–{p.last}") + f" of {what}, each whole"
    return said + f" · {p.chars:,} chars" + (f" · {p.named} too large to print here, named in one line" if p.named else "")


def _section(path: Path, name: str, span: Span, addr: Address, budget: int, kind: str) -> "tuple[str, bool, int]":
    what, unit = ("the section" if span.title else "the head"), _unit(span)
    p, body, read = _walked(path, name, span, addr, budget, kind)
    here = _address(name, span, addr.item, addr.char)
    if not p.first:
        return (f"{NOT_OPENED_LEAD}{_address(name, span, addr.item or 1)}]] — {what} has {p.count} {unit}{'' if p.count == 1 else 's'}\n",
                False, read)
    if p.piece is not None and not p.piece.text:
        return f"{NOT_OPENED_LEAD}{here}]] — {unit} {p.first} has {p.piece.chars:,} characters\n", False, read
    whole = p.first == 1 and p.ended and not p.named and not addr.item
    said = f"the whole {what.split()[-1]}, {p.chars:,} chars" if whole else _said(p, what, unit)
    return f"{OPENED_LEAD}{here}]] — {said}\n{body}", bool(p.chars), read


def _page(path: Path, name: str, parts: "list[Span]", budget: int, kind: str) -> "tuple[str, bool, int]":
    """A page over the budget, asked for by its name ( items 2, 8): its HEAD, then ONE line a section — and
    a transcript's raw part is one section, so a page of 287 MB opens as its head and one line.
    """
    head, sections = parts[0], parts[1:]
    p, body, read = _walked(path, name, head, Address(name, ""), budget, kind)
    if not p.first:
        said = "no text before its first section"
    elif p.ended and not p.named:
        said = f"its head whole ({p.chars:,} chars)"
    else:
        said = _said(p, "its head" if sections else "the page", "item")
    lines = link_lines(name, sections, budget)
    size = f"{parts[-1].end:,} bytes" if parts[-1].raw else f"{sum(s.chars for s in parts):,} chars"
    return (f"{OPENED_LEAD}{name}]] — {size}, more than one answer holds: {said}"
            + (", then one line a section" if lines else "") + f"\n{body}"
            + (f"Its sections:\n{lines}" if lines else "")), bool(p.chars or lines), read


def render(path: Path, addr: Address, kind: str, budget: int) -> "tuple[str, bool, int]":
    """The answer to `addr` on the page at `path`: `(what to print, whether any of the page is in it, bytes
    read)`.
    """
    name = addr.page
    if addr.section is None:
        with path.open("rb") as fh:
            raw = fh.read(4 * budget + 1)               # a character is at most four bytes: enough to know it fits
        text = raw.decode("utf-8", "replace")
        if len(raw) <= 4 * budget and len(text) <= budget:
            return (f"{OPENED_LEAD}{name}]] — the whole page, {len(text):,} chars\n{text}"
                    + ("" if text.endswith("\n") else "\n")), True, len(raw)
    parts = spans(path, kind)
    scanned = parts[-1].start if parts[-1].raw else parts[-1].end
    if addr.section is None:
        text, delivered, read = _page(path, name, parts, budget, kind)
    elif not addr.section:
        text, delivered, read = _section(path, name, parts[0], addr, budget, kind)
    else:
        found = _find(parts[1:], addr.section)
        if len(found) != 1:
            said = f"{len(found)} sections begin with it" if found else "no section begins with it"
            return (f"{NOT_OPENED_LEAD}{name}#{addr.section}]] — {said}. Its sections:\n" + link_lines(name, parts[1:], budget),
                    False, scanned)
        text, delivered, read = _section(path, name, found[0], addr, budget, kind)
    return text, delivered, scanned + read
