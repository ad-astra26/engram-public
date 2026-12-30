"""The ONE way a JSONL file is cut into records."""
from __future__ import annotations


def lines(text: str) -> "list[str]":
    r"""`text` split on `\n` only — a trailing `\r` dropped from each line (the CRLF parity `splitlines`
    gave), and no empty piece after a final `\n`.
    """
    if not text:
        return []
    out = [ln[:-1] if ln.endswith("\r") else ln for ln in text.split("\n")]
    if out and out[-1] == "" and text.endswith("\n"):
        out.pop()
    return out
