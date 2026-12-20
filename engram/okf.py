"""OKF export — Google Open Knowledge Format v0.1 interop."""
from __future__ import annotations

import re
from pathlib import Path

from engram.chain import Chain
from engram.store import Page, Store

_WIKILINK = re.compile(r"\[\[([a-z0-9][a-z0-9-]*)\]\]")


def _frontmatter(page: Page) -> str:
    lines = [
        f"type: {page.kind or 'concept'}",                 # OKF REQUIRED
        f"title: {page.name.replace('-', ' ')}",           # recommended
    ]
    if page.summary:
        lines.append(f"description: {page.summary}")
    if page.projects:
        lines.append(f"tags: [{', '.join(page.projects)}]")
    if page.verified_claim:                                # a recorded date (provenance), not the trust axis
        lines.append(f"timestamp: {page.verified_claim}")
    # Engram's own layer, preserved as custom keys (OKF: consumers preserve unknown keys).
    lines.append(f"engram_name: {page.name}")
    lines.append(f"engram_source_authority: {page.source_authority}")
    lines.append(f"engram_used: {page.used}")
    return "\n".join(lines)


def _md_links(body: str) -> str:
    return _WIKILINK.sub(lambda m: f"[{m.group(1)}](/{m.group(1)}.md)", body)


def export_okf(store: Store, dest: Path) -> dict:
    """Write a spec-clean OKF v0.1 bundle of the store to `dest`. Returns a small status dict."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    pages = store.pages()

    for page in pages:
        (dest / f"{page.name}.md").write_text(  # unsealed-ok: an OKF EXPORT folder, not a store
            f"---\n{_frontmatter(page)}\n---\n{_md_links(page.body)}", encoding="utf-8")

    # index.md — reserved: NO frontmatter, sections + bullet markdown-links with descriptions.
    by_kind: dict[str, list[Page]] = {}
    for page in pages:
        by_kind.setdefault(page.kind or "concept", []).append(page)
    idx = ["# Knowledge index", ""]
    for kind in sorted(by_kind):
        idx.append(f"## {kind}")
        for page in by_kind[kind]:
            idx.append(f"- [{page.name}](/{page.name}.md) — {page.summary}")
        idx.append("")
    (dest / "index.md").write_text("\n".join(idx) + "\n", encoding="utf-8")

    # log.md — reserved: change history, ISO date headings (YYYY-MM-DD), newest first.
    by_day: dict[str, list] = {}
    for ev in Chain(store.log_path).events():
        by_day.setdefault(ev.ts[:10], []).append(ev)
    log = ["# Log", ""]
    for day in sorted(by_day, reverse=True):
        log.append(f"## {day}")
        for ev in by_day[day]:
            log.append(f"- {ev.kind}: {ev.page}")
        log.append("")
    (dest / "log.md").write_text("\n".join(log) + "\n", encoding="utf-8")

    return {"pages": len(pages), "dest": str(dest)}
