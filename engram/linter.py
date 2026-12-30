"""The linter — the anti-rot pass; lint is not optional."""
from __future__ import annotations

from dataclasses import dataclass

from engram.store import Store


#: Kinds whose inbound links are DERIVED rather than stored, so "nothing links to it" is their
#: normal state and not a defect.
_DERIVED_LINK_KINDS = frozenset({"session-frame", "thread"})


def _records_speech(kind: str) -> bool:
    """Is this kind's body a RECORD of what was said, rather than an assertion of its own?"""
    from engram import schema
    spec = schema.TYPES.get(kind) if isinstance(schema.TYPES, dict) else None
    if spec is None:
        for t in (schema.TYPES.values() if isinstance(schema.TYPES, dict) else schema.TYPES):
            if getattr(t, "kind", None) == kind:
                spec = t
                break
    # ⚠️ An UNKNOWN kind is checked, not exempted. Failing open here would let a typo'd or retired
    # kind silently stop being linted, which is the false green this module exists to produce less of.
    return bool(spec is not None and getattr(spec, "actr", "") == "episodic")


ADVISORY_KINDS = frozenset({"orphan", "retired-link"})


@dataclass(frozen=True)
class Defect:
    kind: str   # "missing" | "orphan" | "retired-link"
    page: str
    detail: str = ""

    @property
    def advisory(self) -> bool:
        """Is this a smell rather than a fault? ⛔ FAILS CLOSED — a kind nobody has classified counts as a
        DEFECT, because the opposite default lets a new fault vanish from the number by being new.
        """
        return self.kind in ADVISORY_KINDS


class Linter:
    def __init__(self, store: Store, pages: list | None = None):
        self._pages = pages
        self.store = store

    def run(self) -> list[Defect]:
        pages = self._pages if self._pages is not None else self.store.pages()
        names = {p.name for p in pages}
        from engram import rename as _rename
        try:
            mapping = _rename.rename_map(self.store)
        except Exception as exc:                  # noqa: BLE001 — a lint may not fail on bookkeeping
            from engram import logs as _logs
            _logs.swallowed("linter", "reading the rename map", exc, advisory=True)
            mapping = {}
        inbound: set[str] = set()
        for p in pages:
            inbound.update(p.links)
        from engram import retire as _retire
        from engram.frames import RETIRED_DIR
        # what left on purpose: the copies this machine keeps, and every name the log says was retired. The folder is not
        # synced and the log is, so a device that never held the page knows it from the log. A renamed name is no
        # retirement: a link that still carries it is judged by the page it was renamed to.
        retired = {f.stem for f in (self.store.root / RETIRED_DIR).glob("*.md")}
        try:
            retired |= {n for n, d in _retire.departed(self.store).items() if d.how == _retire.RETIRED}
        except Exception as exc:                  # noqa: BLE001 — a lint may not fail on bookkeeping
            from engram import logs as _logs
            _logs.swallowed("linter", "reading the retirements", exc, advisory=True)

        defects: list[Defect] = []
        for p in pages:
            if not _records_speech(p.kind):
                for link in p.links:
                    leads_to = _rename.canonical(link, mapping)       # a link is judged by the page its name leads to today
                    if leads_to not in names:
                        # a target retired on purpose is said, never counted as rot
                        defects.append(Defect("retired-link" if leads_to in retired else "missing", p.name, link))
            if p.name not in inbound and p.kind not in _DERIVED_LINK_KINDS:
                defects.append(Defect("orphan", p.name))
        return defects
