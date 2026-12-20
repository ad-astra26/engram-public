"""phase 6 — the DERIVED page types: `wiki`, `arc`, `session-brief`."""
from __future__ import annotations

from collections import Counter, defaultdict

from engram import grounding
from datetime import date
from engram import pending as _pending

#: A cluster must have at least this many atoms to be worth a hub page. Below it the "wiki" page
#: would just be a second copy of one atom — the accretion failure this schema exists to end.
MIN_CLUSTER = 3

#: Hard bound on how many hub pages a single pass may create. A synthesis that can write unboundedly
#: is how turned 168 pages into 1,120 in one tick; the bound is the lesson, not the number.
MAX_WIKI_PAGES = 140


def _prefix(name: str, words: int = 3) -> str:
    return "-".join(name.split("-")[:words])


_ROOT_RANK = {"gotcha": 1, "fix": 1, "infra": 2, "command": 2}

_CONNECTORS = ("discussion", "epi", "mile")


class Component:
    """One connected component of the link graph — the unit of a wiki page."""

    def __init__(self, atoms: set, root: str, root_kind: str):
        self.atoms, self.root, self.root_kind = atoms, root, root_kind

    def __repr__(self) -> str:
        return f"<Component root={self.root!r} ({self.root_kind}) atoms={len(self.atoms)}>"


WIKI_COSINE = 0.80


def _row_vectors(store) -> dict:
    """`{page name: vector}` from the embedding cache the slow lane already maintains."""
    try:
        from engram import embed as _embed
        from engram.router import _index_rows
        cache = _embed.load_cache(store)
        if not cache:
            return {}
        idx = "\n".join(store.index_path_for(ns).read_text(encoding="utf-8")
                        for ns in store.searched_namespaces()
                        if store.index_path_for(ns).exists())
        out = {}
        for name, row in _index_rows(idx):
            v = cache.get(_embed.row_key(name, row))
            if v:
                out[name] = v
        return out
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("synthesis", "reading row vectors for wiki clustering", exc, advisory=False)
        return {}


def _cosine_adjacency(vectors: dict, nodes: set, threshold: float) -> dict:
    """Undirected adjacency over pages whose rows are semantically the same topic."""
    import math
    names = [n for n in nodes if n in vectors]
    unit = {}
    for n in names:
        v = vectors[n]
        m = math.sqrt(sum(x * x for x in v)) or 1.0
        unit[n] = [x / m for x in v]
    adj: dict[str, set] = defaultdict(set)
    for i in range(len(names)):
        a = unit[names[i]]
        for j in range(i + 1, len(names)):
            if sum(x * y for x, y in zip(a, unit[names[j]])) >= threshold:
                adj[names[i]].add(names[j])
                adj[names[j]].add(names[i])
    return adj


def wiki_components(store) -> list["Component"]:
    """`[Component]` — one per connected component of the DECLARED link graph."""
    from engram import schema as _schema

    derived = set(_schema.derived_views()) | {"arc", "session-brief", "secret"}
    pages = [p for p in store.pages() if (p.kind or "") not in derived]
    kinds = {p.name: (p.kind or "") for p in pages}
    nodes = set(kinds)

    vectors = _row_vectors(store)
    adjacency: dict[str, set] = _cosine_adjacency(vectors, nodes, WIKI_COSINE) if vectors else defaultdict(set)
    if not vectors:
        for page in pages:
            for link in (page.links or []):
                if link in nodes:
                    adjacency[page.name].add(link)
                    adjacency[link].add(page.name)

    seen: set = set()
    out: list[Component] = []
    for start in sorted(nodes):
        if start in seen:
            continue
        stack, group = [start], set()
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            group.add(node)
            stack.extend(adjacency[node] - seen)

        knowledge = {n for n in group if kinds[n] not in _CONNECTORS}
        rooted = sorted((n for n in knowledge if kinds[n] in _ROOT_RANK),
                        key=lambda n: (_ROOT_RANK[kinds[n]], n))
        if not rooted or len(knowledge) < MIN_CLUSTER:
            continue
        out.append(Component(knowledge, rooted[0], kinds[rooted[0]]))
    return out


SYNTHESIS_VERSION = 2


def _component_hash(store, component: "Component") -> str:
    """The identity of a component's INPUTS **and of the generator** — atom set, each atom's content hash,
    and `SYNTHESIS_VERSION`.
    """
    import hashlib

    from engram.store import page_hash

    by_name = {p.name: p for p in store.pages()}
    parts = [f"{n}:{page_hash(by_name[n])}" for n in sorted(component.atoms) if n in by_name]
    parts.append(f"v{SYNTHESIS_VERSION}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _component_projects(component: "Component", by_name: dict) -> list[str]:
    """Which project(s) this page belongs to — DERIVED from its atoms."""
    sets = [set(by_name[n].projects or []) for n in component.atoms if n in by_name]
    sets = [s for s in sets if s]
    if not sets:
        return ["engram"]
    shared = set.intersection(*sets)
    return sorted(shared) if shared else sorted(set().union(*sets))


def _llm_prose(store):
    """The `wiki` prose writer, or `None` when the profile does not enable `llm`."""
    from engram import config as _config

    if not _config.load(store.root).enables("llm"):
        return None

    def write(atoms: list[str]) -> str:
        from engram import llm

        by_name = {p.name: p for p in store.pages()}
        material = "\n".join(
            f"- {n}: {(by_name[n].summary or '').strip()[:200]}" for n in atoms if n in by_name)
        prompt = (
            "You are writing ONE short topic page for a coding agent's private knowledge base.\n"
            "It is read deliberately, never injected mid-work, so it may be a few paragraphs.\n\n"
            "🚨 EVERY CLAIM MUST BE SUPPORTED BY THE ATOMS BELOW. Compress and connect them; never\n"
            "add. A mechanical check refuses prose whose distinctive terms are not already in the\n"
            "atoms, and a refused page is DISCARDED, not corrected — so do not reach for knowledge\n"
            "you have from elsewhere, however certain you are of it.\n\n"
            "Say what this topic IS and what the atoms collectively establish. Use their own words\n"
            "for anything specific: identifiers, error strings, file names, numbers.\n"
            "No heading, no bullet list, no preamble — just the prose.\n\n"
            f"ATOMS:\n{material}\n")
        return llm.complete(prompt, store_root=store.root, op="wiki") or ""

    return write


def build_wiki(store, apply: bool = False, write_prose=None) -> dict:
    """Rebuild `wiki` pages — one per connected component, prose GROUNDED in its atoms."""
    from engram import naming

    components = wiki_components(store)
    ledes = {p.name: (p.summary or "").strip() for p in store.pages()}
    existing = {p.name: (p.raw or "") for p in store.pages() if (p.kind or "") == "wiki"}

    written = refused = unchanged = 0
    kept: set = set()
    for component in sorted(components, key=lambda c: c.root)[:MAX_WIKI_PAGES]:
        name = naming.page_name("wiki", component.root)
        digest = _component_hash(store, component)

        # THE BOUND. An unchanged component costs nothing: no model call, no rewrite.
        # is the scar — an unbounded sweep took 168 pages to 1,120 in one tick.
        if f"inputs: {digest}" in existing.get(name, ""):
            unchanged += 1
            kept.add(name)
            continue

        atoms = sorted(component.atoms)
        atoms_text = "\n".join(f"{a} {ledes.get(a, '')}" for a in atoms)

        prose = ""
        if write_prose is not None:
            prose = (write_prose(atoms) or "").strip()
            if prose and not grounding.is_grounded(prose, atoms_text):
                # REFUSED, and the page is left exactly as it was. A wiki page is on the recall path
                # in place of retired facts; ungrounded, it is generated text a future session cannot
                # tell from something we established.
                refused += 1
                continue

        projects = _component_projects(component, {p.name: p for p in store.pages()})
        body = ["---", f"name: {name}", "kind: wiki", f"projects: [{', '.join(projects)}]",
                f"generated: {date.today().isoformat()}", f"inputs: {digest}",
                f"links: [{', '.join(atoms)}]", "---"]
        if prose:
            body += [prose, ""]
        body.append(f"# {component.root.replace('-', ' ')}")
        body.append("")
        for atom in atoms:
            body.append(f"- [[{atom}]] — {ledes.get(atom, '')[:120]}")
        body += ["", f"*Derived from {len(atoms)} atoms, rooted at `{component.root_kind}`. Rebuilt "
                     f"only when its atoms change. Never authored, never injected.*"]
        if apply:
            # derived view: ENVELOPE only (`authorable=False`, so no judgement slots are owed).
            from engram import schema as _sch
            _sch.validate("wiki", name=name, summary=(prose or component.root), projects=projects)
            # attribution-ok: a `wiki` is 100% DERIVED — rebuilt from the
            # atoms beneath it, owned by no session. The atoms carry the provenance.
            _pending.write_page(store.pages_dir / f"{name}.md", "\n".join(body) + "\n")
        kept.add(name)
        written += 1

    dropped = 0
    if apply:
        for stale in [n for n in existing if n not in kept]:
            (store.pages_dir / f"{stale}.md").unlink(missing_ok=True)
            dropped += 1

    return {"wiki_components": len(components), "wiki_written": written,
            "wiki_refused": refused, "wiki_unchanged": unchanged, "wiki_dropped": dropped}


def build_session_brief(store, project: str, apply: bool = False) -> dict:
    """The `SessionStart` orientation page — DERIVED, never authored."""
    from engram import naming, session as _session
    from engram.chain import Chain

    sessions = [s for s in _session.sessions_from(Chain(store.chain_path("session")))
                if s.project == project]
    pages = store.pages()
    unattested = sum(1 for p in pages if p.status == "provisional")
    decayed = sum(1 for p in pages if p.status == "decayed")
    name = naming.page_name("session-brief", project)
    body = ["---", f"name: {name}", "kind: session-brief", f"projects: [{project}]",
            f"generated: {date.today().isoformat()}", "---",
            f"# {project} — where things stand", "",
            "*Derived at every maintenance pass. Never authored.*", "",
            f"- pages: **{len(pages)}** · provisional {unattested} · decayed {decayed}",
            f"- sessions recorded: **{len(sessions)}**",
            f"- last session: {max((s.start for s in sessions), default='—')}"]
    if apply:
        _pending.write_page(store.pages_dir / f"{name}.md", "\n".join(body) + "\n")
    return {"brief_written": 1 if apply else 0}


def synthesise(store, project: str = "engram", apply: bool = False) -> dict:
    """All three derived layers, in one pass — what the daemon calls."""
    if apply:
        store.pages_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    out.update(build_wiki(store, apply, write_prose=_llm_prose(store)))
    out.update(build_session_brief(store, project, apply))
    return out
