"""THE RETRIEVABILITY ORACLE — ·."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: How many results a probe may look through. A page that is not in the top-k for its OWN question is
#: not reachable in practice, whatever its score. Kept equal to the ask default so the oracle judges
#: the same window a reader gets, rather than a friendlier one.


@dataclass(frozen=True)
class Accusation:
    """One page, one verdict. `accused=False` means UNMEASURED — never *fine*."""

    page: str
    kind: str
    accused: bool
    detail: str


def _index(root: Path) -> str:
    from engram.store import Store

    store = Store(root)
    namespaces = store.searched_namespaces()
    if not all(store.index_path_for(ns).exists() for ns in namespaces):
        store.build_index()
    return "\n".join(store.index_path_for(ns).read_text(encoding="utf-8") for ns in namespaces)


def _k(root: Path, k: int | None) -> int:
    """the yardstick asks with the k `ask` itself returns (`config.ask_default_k`), never a constant of its
    own: a gauge measuring 3 while `ask` returns 5 would be a fact with two homes.
    """
    if k is not None:
        return k
    from engram import config
    return config.load(root).ask_default_k


def _ranked(root: Path, text: str, k: int) -> list[str]:
    """The page names a REAL question would surface — the product path, minus the recording."""
    from engram import router

    return list(router.ask(root, text, k).citations)


def check(root: Path, page: str, kind: str, probe_text: str, k: int | None = None) -> Accusation | None:
    """`None` when the page answers its own question. An `Accusation` otherwise — or an UNMEASURED verdict
    for a kind that has no question side, because a silent skip reads as a clean bill.
    """
    from engram import schema

    if reason := schema.NO_PROBE.get(kind, ""):
        return Accusation(page, kind, False, f"UNMEASURED — {reason}")
    if not (probe_text or "").strip():
        return Accusation(page, kind, False,
                          f"UNMEASURED — `{page}` declares no value in its question-side slot "
                          f"(`{schema.get(kind).context_slot}`); it is likely free prose predating "
                          f"typed slots. Not a defect, and not a clean bill either.")
    k = _k(root, k)
    found = _ranked(root, probe_text, k)
    if page in found:
        return None
    return Accusation(page, kind, True,
                      f"`{page}` is NOT in the top {k} for its own question "
                      f"({probe_text.strip()[:70]!r}) — those were: {', '.join(found) or 'nothing'}. "
                      f"A future session asking this will not find it.")


def _authorable(root: Path, kind: str = ""):
    """The pages a question can come from — every authorable page (of `kind`, when given), in name order."""
    from engram import schema
    from engram.store import Store

    store, wanted = Store(root), set(schema.authorable())
    if not store.pages_dir.is_dir():
        return
    for path in sorted(store.pages_dir.glob("*.md")):
        page = store._admit(path)
        if page is not None and page.kind in wanted and (not kind or page.kind == kind):
            yield page


def sweep(root: Path, kind: str = "", limit: int = 0) -> tuple[list[Accusation], int, int]:
    """Probe every authorable page. Returns `(accusations, probed, skipped)`."""
    from engram import schema

    pages = list(_authorable(root, kind))
    probed, out = 0, []
    for page in pages:
        if limit and probed >= limit:
            break
        slot = schema.get(page.kind).context_slot
        verdict = check(root, page.name, page.kind, _slot_value(root, page, slot) if slot else "")
        probed += 1
        if verdict is not None:
            out.append(verdict)
    return out, probed, len(pages) - probed


def _slot_value(root: Path, page, slot: str) -> str:
    """The page's probe text — the value of its declared question-side slot."""
    import re

    try:
        body = (Path(root) / "pages" / f"{page.name}.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    label = slot.replace("_", " ").title()
    m = re.search(rf"^\*\*{re.escape(label)}:\*\*\s*(.+?)(?=\n\*\*|\n##|\Z)", body, re.S | re.M)
    return (m.group(1).strip() if m else "")


def questions(root: Path, kind: str = "") -> list[tuple[str, str, str]]:
    """`(page, kind, question)` for every page whose AUTHOR declared what it answers."""
    from engram import schema

    out: list[tuple[str, str, str]] = []
    for page in _authorable(root, kind):
        slot = schema.get(page.kind).context_slot
        if not slot:
            continue
        value = schema.parse_slots(page.kind, page.body).get(slot, "").strip()
        if value:
            out.append((page.name, page.kind, value))
    return out


def score(root: Path, kind: str = "", limit: int = 0, k: int | None = None, *, seed: str | None = None) -> dict:
    """**The number R0 exists to produce**: of the questions whose answer we know, what fraction does
    recall actually answer?
    """
    k = _k(root, k)
    pairs = questions(root, kind)
    if seed is not None and limit and limit < len(pairs):
        import random
        pairs_asked = random.Random(str(seed)).sample(pairs, limit)
    else:
        pairs_asked = pairs
    asked = answered = 0
    misses: list[str] = []
    for page, _kind, question in pairs_asked:
        if limit and asked >= limit:
            break
        asked += 1
        if page in _ranked(root, question, k):
            answered += 1
        elif len(misses) < 20:
            misses.append(page)
    return {"asked": asked,
            "answered": answered,
            "rate": (answered / asked) if asked else None,
            "unmeasured": 0,
            "skipped": len(pairs) - asked,
            "misses": misses}


def paraphrase_score(root: Path, set_path, k: int | None = None) -> dict:
    """the REALISTIC case: a hand-checked set of `{page, q}` paraphrases through the real `ask`."""
    import json
    k = _k(root, k)
    rows = json.loads(Path(set_path).read_text(encoding="utf-8"))
    pages = Path(root) / "pages"
    # a row names its right page(s) — `page` (the paraphrase set) or `pages` (the real-question set, any of them
    # cited is a hit); `pages: ` is a question NO page answers — missing knowledge, counted apart, never a recall miss
    # (amended): a `partial: true` question has no FULL answer — counted apart, never a hit and never a miss
    partial = sum(1 for r in rows if r.get("partial"))
    want = [(r["q"], [r["page"]] if "page" in r else list(r.get("pages") or [])) for r in rows if not r.get("partial")]
    none = sum(1 for _q, ps in want if not ps)
    answerable = [(q, ps) for q, ps in want if ps]
    present = [(q, [x for x in ps if (pages / f"{x}.md").exists()]) for q, ps in answerable]
    present = [(q, ps) for q, ps in present if ps]
    answered = sum(1 for q, ps in present if set(ps) & set(_ranked(root, q, k)))
    return {"asked": len(present), "answered": answered, "rate": (answered / len(present)) if present else None,
            "present": len(present), "total": len(answerable), "none": none, "partial": partial}
