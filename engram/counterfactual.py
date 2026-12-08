"""The grep counterfactual — ONE definition of "what recall saved you"."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

#: Query tokenisation for the counterfactual. Mirrors `router._tokens` deliberately: the baseline must
#: search for what recall searched for, or the two sides are not comparable.
_TOKEN = re.compile(r"[a-z0-9]+")
MIN_TERM_LEN = 2


def terms(query: str) -> list[str]:
    """The search terms a blind `grep` would be given for this query."""
    return [t for t in _TOKEN.findall(query.lower()) if len(t) > MIN_TERM_LEN]


@dataclass(frozen=True)
class Counterfactual:
    """What a blind grep would have cost, in bytes."""

    line_bytes: int
    file_bytes: int
    n_files: int

    def saved_against(self, bytes_read: int) -> int:
        """The ONE net figure. SIGNED — a negative number is a real answer, not a bug."""
        return self.line_bytes - bytes_read


CORPUS = "surfaceable"


def measure(paths: Iterable[Path], search_terms: list[str]) -> Counterfactual:
    """Count what grepping `paths` for `search_terms` would have cost."""
    if not search_terms:
        return Counterfactual(0, 0, 0)
    line_bytes = file_bytes = n_files = 0
    for p in paths:
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lowered = text.lower()
        if not any(t in lowered for t in search_terms):
            continue
        n_files += 1
        file_bytes += len(text.encode("utf-8"))
        for i, line in enumerate(text.splitlines(), 1):
            if any(t in line.lower() for t in search_terms):
                line_bytes += len(f"{p.name}:{i}:{line}\n".encode("utf-8"))
    return Counterfactual(line_bytes, file_bytes, n_files)


def recall_savings(rows: "Iterable[dict]", pages_dir: Path) -> "tuple[float | None, int]":
    """`(percent, rows_counted)` — the saving the published claim NAMES."""
    read = grep = counted = 0
    for cb, g in _ratified(rows, pages_dir):
        read, grep, counted = read + cb, grep + g, counted + 1
    if not counted or grep <= 0:
        return None, 0
    return 100.0 * (grep - read) / grep, counted


def _ratified(rows: "Iterable[dict]", pages_dir: Path) -> "Iterator[tuple[int, int]]":
    """`(context, baseline)` for every row that carries the evidence — THE ONE ROW RULE."""
    for r in rows:
        cb = r.get("context_bytes")
        if not isinstance(cb, int):
            cited = r.get("cited")
            if not isinstance(cited, list):
                continue                      # no evidence either way — excluded
            cb = context_bytes(pages_dir, cited)
        g = r.get("grep_line_bytes")
        if not isinstance(g, int) or g <= 0:
            continue                          # no baseline ⇒ no saving
        yield cb, g


def recall_saved_bytes(rows: "Iterable[dict]", pages_dir: Path) -> "tuple[int, int]":
    """`(bytes, rows_counted)` an ask kept out of its caller's context against grep —. The quantity
    `recall_savings` is the percentage of, over exactly its rows. ⛔ Never `bytes_saved`: that is the
    asking process's disk I/O, kept on the rows with its old meaning and read by nothing that publishes.
    """
    saved = counted = 0
    for cb, g in _ratified(rows, pages_dir):
        saved, counted = saved + (g - cb), counted + 1
    return saved, counted


def context_bytes(pages_dir: Path, citations: Iterable[str]) -> int:
    """Bytes an `ask` puts into the caller's context: its citation lines + the pages it cited."""
    total = 0
    for name in citations:
        total += len(f"[[{name}]]\n".encode("utf-8"))
        page = Path(pages_dir) / f"{name}.md"
        try:
            total += page.stat().st_size
        except OSError:
            continue                      # a cited page that is gone contributes nothing, honestly
    return total
