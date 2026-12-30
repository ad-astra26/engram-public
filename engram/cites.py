"""The cite event's content slot — ONE definition of its format."""
from __future__ import annotations

#: The same separator `advise/ledger.py:EDGE_SEP` uses for the offer's own multi-slot content. One
#: idiom across both chains, so a reader of either learns the convention once.
SEP = "\x1f"


def slot(query_hash: str, session_id: str | None) -> str:
    """The content slot for a cite. Sessionless cites are byte-identical to the form cites had before they
    carried a session.
    """
    return f"{query_hash}{SEP}{session_id}" if session_id else query_hash


def query_of(content_hash: str) -> str:
    """The query half — what `used` keys on. Works unchanged on a bare hash, the form cites had before they
    carried a session.
    """
    return (content_hash or "").split(SEP)[0]


def session_of(content_hash: str) -> str:
    """The session half, or `""` for a cite sealed before cites carried one."""
    parts = (content_hash or "").split(SEP)
    return parts[1] if len(parts) > 1 else ""
