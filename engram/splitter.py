"""Splitting a coarse page into focused blocks — a LADDER, so it works on any corpus."""
from __future__ import annotations

import re

#: A block above this many characters is still coarse — the very condition splitting exists to fix.
#: Roughly 500 tokens: small enough that recall surfaces a focused idea, large enough to keep an
#: argument intact.
MAX_BLOCK_CHARS = 2000

#: Below this, a block is not worth standing alone; it is packed with its neighbours instead. Pages
#: that still end up collectively tiny are re-fused by `atomize.merge_undersized`.
MIN_BLOCK_CHARS = 200

#: A page under this is already focused. Splitting it would manufacture the orphan-atom problem.
COARSE_THRESHOLD = 1200

_HEADING = re.compile(r"^#{2,4}\s+\S", re.MULTILINE)
_DIGEST_Q = re.compile(r"^- \*\*Q:\*\*", re.MULTILINE)


def _by_pattern(text: str, pattern: re.Pattern[str]) -> list[str]:
    """Split at every match of `pattern`, keeping the delimiter with the block it introduces."""
    starts = [m.start() for m in pattern.finditer(text)]
    if len(starts) < 2:
        return []
    bounds = starts + [len(text)]
    return [text[bounds[i]:bounds[i + 1]].strip() for i in range(len(starts))]


def _pack(chunks: list[str], joiner: str) -> list[str]:
    """Greedily pack chunks into blocks under `MAX_BLOCK_CHARS`."""
    blocks: list[str] = []
    current = ""
    for chunk in chunks:
        candidate = f"{current}{joiner}{chunk}" if current else chunk
        if current and len(candidate) > MAX_BLOCK_CHARS:
            blocks.append(current)
            current = chunk
        else:
            current = candidate
    if current:
        blocks.append(current)
    return blocks


def _hard_wrap(text: str) -> list[str]:
    """Last resort: cut on sentence ends near the size budget, else mid-text."""
    out: list[str] = []
    rest = text.strip()
    while len(rest) > MAX_BLOCK_CHARS:
        window = rest[:MAX_BLOCK_CHARS]
        cut = max(window.rfind(". "), window.rfind("\n"))
        cut = cut + 1 if cut > MIN_BLOCK_CHARS else MAX_BLOCK_CHARS
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        out.append(rest)
    return out


def split(text: str) -> list[str]:
    """Split `text` into focused blocks, or `[]` if it is already focused enough to leave alone."""
    body = text.strip()
    if len(body) <= COARSE_THRESHOLD:
        return []

    for pattern in (_HEADING, _DIGEST_Q):        # rungs 1 and 2 — real structure, author's or ours
        blocks = _by_pattern(body, pattern)
        if len(blocks) > 1:
            return _flatten(blocks)

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(paragraphs) > 1:                      # rung 3 — needs no convention: a stranger's notes
        packed = _pack(paragraphs, "\n\n")
        if len(packed) > 1:
            return _flatten(packed)

    return _hard_wrap(body)                      # rung 4 — no structure at all


def _flatten(blocks: list[str]) -> list[str]:
    """Guarantee the size contract: any block still over budget is itself split by the lower rungs."""
    out: list[str] = []
    for block in blocks:
        if len(block) <= MAX_BLOCK_CHARS:
            out.append(block)
            continue
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", block) if p.strip()]
        packed = _pack(paragraphs, "\n\n") if len(paragraphs) > 1 else [block]
        for piece in packed:
            out.extend(_hard_wrap(piece) if len(piece) > MAX_BLOCK_CHARS else [piece])
    return out
