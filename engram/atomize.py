"""Atomize — split a `discussion` into focused parts, so retrieval is cheap by construction."""
from __future__ import annotations

from engram import naming
from engram.naming import slug

import re
from datetime import date

from engram.chain import Chain, content_hash
from engram.store import Store
from engram import pending as _pending

_SECTION = re.compile(r"(?m)^##\s+(.+)$")


def _block_title(block: str, ordinal: int) -> str:
    """A readable title for a mechanically-split block: its own first words."""
    first = next((l.strip().lstrip("#-*> ") for l in block.splitlines() if l.strip()), "")
    first = re.sub(r"\*\*|`", "", first).strip()
    return (first[:60] or f"part {ordinal}")


def atomize(store: Store, page_name: str, min_atom_chars: int = 120, grouper=None) -> list[str]:
    """Split `page_name` into focused atoms; rewrite the parent as an index. Returns atom names."""
    pages = {p.name: p for p in store.pages()}
    page = pages.get(page_name)
    if page is None:
        raise ValueError(f"no page {page_name!r}")

    if (page.kind or "") != "discussion":
        raise ValueError(
            f"refusing to split {page_name!r} (kind={page.kind!r}): splitting is scoped to "
            f"`discussion` alone. The only large free-form text "
            f"in the store is the session transcript; a canonical engram that reads as coarse is a "
            f"page to rewrite, not to split.")

    parts = _SECTION.split(page.body)          # [preamble, head1, body1, head2, body2, ...]
    preamble = parts[0]
    sections = [(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    substantial = [(h, b) for h, b in sections if len(b.strip()) >= min_atom_chars]

    if len(substantial) < 2:                   # a single giant section — ask the grouper for topics
        if grouper is None:
            from engram import llm
            grouper = llm.group_paragraphs
        paras = [p for p in page.body.split("\n\n") if len(p.strip()) > 40]
        groups = grouper(paras) or {}
        grouped = [
            (title, [i for i in idxs if 0 <= i < len(paras)])
            for title, idxs in groups.items()
        ]
        kept = [(t, idxs) for t, idxs in grouped
                if len("\n\n".join(paras[i] for i in idxs).strip()) >= min_atom_chars]

        covered = {i for _, idxs in kept for i in idxs}
        if kept and len(covered) < len(paras):
            missing = sorted(set(range(len(paras))) - covered)
            # `logs.get`, not `logs.swallowed` — nothing was thrown. A refusal by POLICY is not a
            # contained exception, and filing it as one would make a deliberate decision read as a
            # degradation in the log that a future session greps.
            from engram import logs as _logs
            _logs.get("atomize").warning(
                "grouper covered %d/%d paragraphs of %r (dropped %s) — grouping REFUSED, falling "
                "through to the deterministic split, which covers the body by construction",
                len(covered), len(paras), page_name, missing[:8])
            kept = []

        substantial = [(t, "\n\n".join(paras[i] for i in idxs)) for t, idxs in kept]
        preamble = f"# {page.name.replace('-', ' ')}"

    if len(substantial) < 2:
        from engram import splitter
        blocks = splitter.split(page.body)
        if len(blocks) > 1:
            substantial = [(_block_title(b, i), b) for i, b in enumerate(blocks, 1)]
            substantial = [(h, b) for h, b in substantial if len(b.strip()) >= min_atom_chars]
            preamble = f"# {page.name.replace('-', ' ')}"

    if len(substantial) < 2:
        return []                              # not splittable

    chain = Chain(store.log_path)
    atoms: list[tuple[str, str]] = []
    used: set[str] = set()
    for i, (heading, sec_body) in enumerate(substantial):
        # cap the PARENT part so the section slug is always preserved — else long names collide/overwrite.
        atom_name = naming.page_name(page_name, heading, fallback="atom")
        if atom_name in used:                    # defensive: two same-slug sections must not overwrite
            atom_name = naming.page_name(page_name, heading, suffix=str(i), fallback="atom")
        used.add(atom_name)
        atom_path = store.pages_dir / f"{atom_name}.md"
        # attribution-ok: an ATOM inherits its parent's frontmatter verbatim — including the
        # parent's `session:` when it has one. Resolving the CURRENT session here would stamp
        # the atom with whoever happened to run maintenance, not who produced the knowledge.
        _pending.write_page(
            atom_path,
            # `created:`, never `verified:` — a derived atom is `inferred`; it inherits no
            # verification, and `verified` is a live-derived attest projection, never frontmatter.
            f"---\nname: {atom_name}\nkind: {page.kind or 'atom'}\n"
            f"projects: [{', '.join(page.projects)}]\ncreated: {date.today().isoformat()}\n"
            f"source_authority: inferred\nparent: {page_name}\n---\n"
            f"# {heading.strip()}\n\n{sec_body.strip()}\n\n*Atom of [[{page_name}]].*\n", credentials=_pending.WRITER)
        chain.append("atomize", atom_name, content_hash(sec_body))   # provenance for the derived atom
        atoms.append((atom_name, heading.strip()))

    # rewrite the parent as a small index — its frontmatter + provenance untouched, big body gone.
    fm = page.path.read_text(encoding="utf-8").split("\n---\n", 1)[0]
    index_body = (preamble.strip() + "\n\n## Atoms\n"
                  + "\n".join(f"- [[{n}]] — {h}" for n, h in atoms) + "\n")
    _pending.write_page(page.path, f"{fm}\n---\n{index_body}", credentials=_pending.WRITER)
    return [n for n, _ in atoms]
