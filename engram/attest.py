"""THE ATTESTATION WIRE FORMAT — one encoder, one decoder, one home."""
from __future__ import annotations

from dataclasses import dataclass

#: The unit separator. See the module docstring for why it is not `\x1e`.
SEP = "\x1f"


@dataclass(frozen=True)
class Attestation:
    """A decoded attestation payload. `source_hash` is `None` for the 3-field historic form."""

    method: str
    evidence: str
    page_hash: str
    source_hash: str | None = None


def encode(method: str, evidence: str, page_hash: str, source_hash: str | None = None) -> str:
    """The ONE way an attestation payload is written."""
    parts = [method, evidence or "", page_hash]
    if source_hash:
        parts.append(source_hash)
    return SEP.join(parts)


def decode(payload: str) -> Attestation:
    """The ONE way an attestation payload is read — including payloads older than this module."""
    parts = (payload or "").split(SEP)
    return Attestation(
        method=parts[0] if len(parts) > 0 else "",
        evidence=parts[1] if len(parts) > 1 else "",
        page_hash=parts[2] if len(parts) > 2 else "",
        source_hash=parts[3] if len(parts) > 3 else None,
    )


def weight(a: "Attestation", kind_of) -> int:
    """What this attestation WEIGHS for its page — the ONE conversion of an attestation into a weight."""
    from engram.store import ATTEST_METHODS
    w = ATTEST_METHODS.get(a.method, 0)
    if a.method != "observed" or w < 2:
        return w
    kind = kind_of() or ""
    if not kind:
        return w
    from engram import schema as _schema
    declared = _schema.CONFIRMS_BY.get(kind)
    return w if declared and declared[0] == "observed" and a.evidence.startswith(declared[1]) else 0


def kind_reader(store_root):
    """`kind_of(page_name) -> str` for `weight`, reading each page's frontmatter ONCE. `""` for a page that
    is gone.
    """
    from pathlib import Path
    import re as _re
    from engram import paths as _paths
    cache: dict[str, str] = {}

    def kind_of(page: str) -> str:
        if page not in cache:
            f = Path(store_root) / "pages" / f"{page}.md"
            m = _re.search(r"^kind:\s*(\S+)", _paths.read_frontmatter(f), _re.M) if f.exists() else None
            cache[page] = m.group(1) if m else ""
        return cache[page]
    return kind_of

