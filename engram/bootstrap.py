"""Bootstrap — seed the store from an existing memory tree."""
from __future__ import annotations

from engram import naming, schema
from engram.naming import slug

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from engram.chain import Chain, content_hash
from engram.store import Store
from engram import pending as _pending

ROOTS = ("CLAUDE.md", "MEMORY.md", "memory/MEMORY.md")

#: Markdown links `[label](path.md)` and bare `path.md` references — how memory indexes point at
#: their topic files. `[[wikilinks]]` are deliberately NOT followed here: they address Engram pages,
#: not files on disk.
_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)]+\.md)\)")
_BARE_PATH = re.compile(r"(?<![\(\w/])([\w./-]+\.md)\b")

#: A `## Heading` starts a new importable section. One section = one page = one durable thing
#: importing a whole file as a single page would recreate the coarse,
#: over-returning pages that atomization exists to split.
_SECTION = re.compile(r"^##+\s+(.+?)\s*$", re.MULTILINE)

#: How deep to follow pointers. Bounded because a memory tree can contain cycles and because an
#: unbounded crawl of someone's home directory is a surprise, not a feature.
MAX_DEPTH = 3


@dataclass(frozen=True)
class Imported:
    """One imported section: the page written, and the source it came from."""

    page: Path
    source: Path
    section: str


def page_name(source: Path, base: Path, section: str) -> str:
    """The DETERMINISTIC page name for a section — the mechanism that makes re-running safe."""
    try:
        rel = source.relative_to(base)
    except ValueError:
        rel = Path(source.name)
    return naming.page_name("mem", rel.as_posix().removesuffix(".md"), section,
                            fallback="section")


def _sections(text: str) -> list[tuple[str, str]]:
    """(heading, body) per `##` section. Text before the first heading is returned as `overview`, so a file
    with no headings still imports instead of silently contributing nothing.
    """
    matches = list(_SECTION.finditer(text))
    if not matches:
        stripped = text.strip()
        return [("overview", stripped)] if stripped else []
    out: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end].strip()
        if body:
            out.append((m.group(1), body))
    return out


def _resolve(ref: str, referrer: Path, base: Path) -> Path | None:
    """Turn a reference found in prose into a real file inside the tree, or None."""
    base = base.resolve()
    candidates = [(referrer.parent / ref), Path(ref).expanduser()]
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved.is_file() and (base == resolved.parent or base in resolved.parents):
            return resolved

    tail = Path(ref).name
    matches = [p for p in base.rglob(tail) if p.is_file()]
    return matches[0].resolve() if len(matches) == 1 else None


def discover(base: Path) -> list[Path]:
    """Every memory file reachable from the roots, following pointers up to `MAX_DEPTH`."""
    base = Path(base)
    seen: dict[Path, None] = {}
    frontier = [(base / name, 0) for name in ROOTS if (base / name).is_file()]

    while frontier:
        path, depth = frontier.pop(0)
        path = path.resolve()
        if path in seen or not path.is_file():
            continue
        seen[path] = None
        if depth >= MAX_DEPTH:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern in (_MD_LINK, _BARE_PATH):
            for ref in pattern.findall(text):
                target = _resolve(ref, path, base)
                if target is not None:
                    frontier.append((target, depth + 1))
    return list(seen)


SPLIT_SECTION_OVER = 4000

_FENCE = re.compile(r"^\s*```")
_LIST_MARK = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")
_HEAD_MARK = re.compile(r"^\s*#{1,6}\s*")


def readable(text: str) -> str:
    """The section as prose a card can show."""
    out, in_fence = [], False
    for line in (text or "").splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = _HEAD_MARK.sub("", _LIST_MARK.sub("", line))
        if line.strip():
            out.append(line.strip())
    return " ".join(" ".join(out).split())


def _split_oversized(heading: str, body: str) -> list[tuple[str, str]]:
    """One `(heading, body)` per recall unit — PARAGRAPH groups when the section is too big to be one."""
    if len(body) <= SPLIT_SECTION_OVER:
        return [(heading, body)]
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(paras) < 2:
        return [(heading, body)]        # nothing to split ON — one honest big page beats an arbitrary cut
    out, buf = [], ""
    for para in paras:
        if buf and len(buf) + len(para) > SPLIT_SECTION_OVER:
            out.append(buf)
            buf = para
        else:
            buf = f"{buf}\n\n{para}" if buf else para
    if buf:
        out.append(buf)
    if len(out) < 2:
        return [(heading, body)]
    # The ordinal is part of the HEADING so `page_name` keeps giving each part a stable, distinct
    # name across runs — identity stays a function of (file, section), which is what makes re-running
    # safe (this module's property 2).
    return [(f"{heading} ({i} of {len(out)})", chunk) for i, chunk in enumerate(out, 1)]


def decode_project(name: str) -> str:
    """The project a bootstrap source belongs to — `""` when the encoded name cannot be resolved."""
    if not name.startswith("-"):
        return name                          # an ordinary directory name; nothing to decode
    parts = [p for p in name.split("-") if p]
    cur = Path("/")
    while parts:
        for take in range(len(parts), 0, -1):
            cand = cur / "-".join(parts[:take])
            if cand.is_dir():
                cur, parts = cand, parts[take:]
                break
        else:
            return ""                        # no real path matches — the caller must be told
    return cur.name


def run(root: Path, base: Path, project: str | None = None) -> list[Imported]:
    """Import every section of every discovered memory file into recallable pages."""
    store = Store(root)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    base = Path(base)
    project = project or decode_project(base.name)
    if not project:
        raise ValueError(
            f"cannot tell which project {base.name!r} belongs to: it looks like an encoded path but "
            f"no directory matches it. Pass --project explicitly. (guessing here filed 355 "
            f"pages under a project that does not exist, where the ranking tie-break never found them.)")
    chain = Chain(store.chain_path("proc"))
    out: list[Imported] = []

    used: dict[str, int] = {}

    for source in discover(base):
        text = source.read_text(encoding="utf-8", errors="ignore")
        for heading, body in [u for h, b in _sections(text) for u in _split_oversized(h, b)]:
            name = page_name(source, base, heading)
            used[name] = used.get(name, 0) + 1
            if used[name] > 1:
                name = f"{name}-{used[name]}"
            try:
                shown_source = source.relative_to(base).as_posix()
            except ValueError:
                shown_source = source.name
            values = {"ask": heading.lstrip("#").strip() or name,
                      "answer": readable(body) or " ".join(body.split())}
            rendered = schema.render(
                "infra", values, name=name, projects=[project],
                created=date.today().isoformat())
            # Provenance bootstrap adds on top of the schema's frontmatter: which file and which
            # revision of it this page came from, so a later session can tell imported material from
            # curated material and see when the source has moved on.
            rendered = rendered.replace(
                "\n---\n",
                f"\nsource_authority: inferred\nsource: {shown_source}\n"
                f"source_sha: {content_hash(body)[:16]}\n---\n", 1)
            page = store.pages_dir / f"{name}.md"
            # attribution-ok: bootstrap imports PRE-EXISTING material (a CLAUDE.md, a memory
            # tree) written before engram ever ran. A session id here would be a false claim.
            _pending.write_page(page, rendered, credentials=_pending.WRITER)
            chain.append("bootstrap", name, content_hash(f"{shown_source}:{heading}:{body}"))
            out.append(Imported(page=page, source=source, section=heading))

    store.build_index()          # recallable only once the router's index sees the new pages
    return out
