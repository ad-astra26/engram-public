"""A chain ships as log-structured SEGMENTS, so an append costs the open segment."""
from __future__ import annotations

from pathlib import PurePosixPath

SEGMENT_EVENTS = 256

#: A chain lives under one of these roots, plus the legacy single-file chain at the store root. That one
#: is migrated on the first append, so an un-migrated store still keeps its history there —
#: the omission that shipped a green `1148 written · 0 missing` while 7,013 events never crossed.
_CHAIN_ROOTS = ("log", "chains")
_LEGACY_CHAIN = "log.jsonl"


def is_chain(rel: str) -> bool:
    """Is this store-relative path an append-only event log, and therefore segmentable?"""
    if rel == _LEGACY_CHAIN:
        return True
    p = PurePosixPath(rel)
    return p.suffix == ".jsonl" and bool(p.parts) and p.parts[0] in _CHAIN_ROOTS


def split(data: bytes) -> list[bytes]:
    """Cut `data` into segments of `SEGMENT_EVENTS` whole lines. Concatenating them returns `data`."""
    lines = data.splitlines(keepends=True)
    if not lines:
        return []
    return [b"".join(lines[i:i + SEGMENT_EVENTS])
            for i in range(0, len(lines), SEGMENT_EVENTS)]


def open_segment(data: bytes) -> int:
    """Index of the segment currently accepting appends — the ONLY one a push may re-send."""
    return len(data.splitlines()) // SEGMENT_EVENTS


def segment_path(rel: str, k: int) -> str:
    """The reserved store-relative "path" segment `k` of `rel` is published under."""
    return f"\x00seg/{k}/{rel}"
