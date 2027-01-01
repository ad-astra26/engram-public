"""The router — index-first retrieval."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from engram.store import Store, ATTEST_METHODS, scorable_row, row_projects

_ROW = re.compile(r"^- \[\[([a-z0-9][a-z0-9-]*)\]\](.*)$", re.MULTILINE)


def _index_rows(index_text: str) -> list[tuple[str, str]]:
    """(page-name, the rest of its index row) for every row in index.md."""
    return [(m.group(1), m.group(0)) for m in _ROW.finditer(index_text)]


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 2}


TIER2_COVERAGE_FLOOR = 0.25


def _idf(rows: list[tuple[str, str]]) -> dict[str, float]:
    """Inverse document frequency over the INDEX rows — the corpus's own opinion of what is common."""
    n = len(rows)
    if n == 0:
        return {}
    from engram.store import scorable_row as _scorable

    df: dict[str, int] = {}
    for _name, row in rows:
        for t in _tokens(_scorable(row)):
            df[t] = df.get(t, 0) + 1
    return {t: math.log(n / c) for t, c in df.items()}


RELEVANCE_FLOOR = 0.15


_IDF_DIR = ".idf"

_IDF_DERIVATION = "2"  # 1 -> raw rows; 2 -> scorable rows


def _rowset_sig(rows: list[tuple[str, str]]) -> str:
    """A cheap identity for the ROW SET being weighed."""
    import hashlib

    # ⚠️ The row TEXT, not the row NAMES. Tier 1 and tier 2 hold the SAME pages and different text —
    # lede against keywords — so a name-based signature collided on exactly the case this fixes, and
    # the two corpora shared a cache entry again. What is weighed is the text; the key must be it.
    h = hashlib.blake2s(digest_size=8)
    for name, row in rows:
        h.update(name.encode("utf-8"))
        h.update(b"\x00")
        h.update(row.encode("utf-8"))
        h.update(b"\x01")
    return f"{len(rows)}-{h.hexdigest()}"


def _idf_key(root, rows=None) -> str:
    from engram.store import Store

    st = Store(root)
    parts = []
    for ns in st.searched_namespaces():
        f = st.index_path_for(ns)
        try:
            stat = f.stat()
            parts.append(f"{f.name}:{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            parts.append(f"{f.name}:gone")
    key = f"v{_IDF_DERIVATION}|" + "|".join(parts)
    # ⛔ The ROW SET is part of the key, never assumed from the index state.
    return key if rows is None else f"{key}|rows:{_rowset_sig(rows)}"


def clear_idf_cache(root) -> None:
    """Delete the derived frequencies. Safe by construction — the next read recomputes them."""
    import shutil
    from engram.store import Store

    shutil.rmtree(Store(root).root / _IDF_DIR, ignore_errors=True)
    _IDF_MEMO.clear()


def prune_idf(root, keep: int = 8) -> int:
    """Keep the `keep` newest memos and every memo of the CURRENT index state; remove the rest. Returns how
    many it removed. Run by `pending.drain`, so the directory is bounded by construction.
    """
    from engram.store import Store

    st = Store(root)
    d = st.root / _IDF_DIR
    if not d.is_dir():
        return 0
    mark = 0
    for ns in st.searched_namespaces():
        try:
            mark = max(mark, st.index_path_for(ns).stat().st_mtime_ns)
        except OSError:
            continue                           # silent-ok: an absent index protects nothing; the newest `keep` still stand
    memos = []
    for p in d.glob("rows-*.json"):
        try:
            memos.append((p.stat().st_mtime_ns, p))
        except OSError:
            continue                           # silent-ok: removed by a concurrent prune between glob and stat
    memos.sort(key=lambda m: m[0], reverse=True)
    removed = 0
    for i, (mtime, p) in enumerate(memos):
        if i < keep or mtime >= mark:
            continue
        p.unlink(missing_ok=True)
        removed += 1
    return removed


#: In-process memo, so a long-lived server pays nothing after its first query. The disk copy is what
#: helps the hooks, which are a fresh process every time.
_IDF_MEMO: dict[str, dict[str, float]] = {}


def _idf_cached(rows: list[tuple[str, str]], root) -> dict[str, float]:
    """`_idf(rows)`, derived once per index state. Falls back to deriving whenever anything is off."""
    import json

    if root is None:
        return _idf(rows)
    try:
        key = _idf_key(root, rows)
    except Exception:                          # silent-ok: no store is a normal call shape
        return _idf(rows)
    if key in _IDF_MEMO:
        return _IDF_MEMO[key]

    from engram.store import Store

    path = Store(root).root / _IDF_DIR / f"rows-{_rowset_sig(rows)}.json"
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        if blob.get("k") == key:
            _IDF_MEMO[key] = blob["idf"]
            return blob["idf"]
    except (OSError, ValueError, KeyError):
        pass                                   # silent-ok: a missing or stale cache is expected

    idf = _idf(rows)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"k": key, "idf": idf}), encoding="utf-8")
    except OSError as exc:                     # a read-only store must still ANSWER
        from engram import logs as _logs

        _logs.swallowed("router", "writing the derived frequencies", exc)
    _IDF_MEMO[key] = idf
    return idf


def select(index_text: str, query: str, k: int = 3, authority: dict[str, int] | None = None,
           prefer_project: str = "", root=None) -> list[str]:
    """Pick up to `k` page names by scoring the query against each INDEX row (never page bodies)."""
    authority = authority or {}
    rows = _index_rows(index_text)
    idf = _idf_cached(rows, root)
    qs = _tokens(query)

    def overlaps() -> list[tuple[float, int, str]]:
        out = []
        for name, row in rows:
            # the PROJECTS segment is metadata and may not earn relevance.
            shared = qs & _tokens(scorable_row(row))
            if shared:
                out.append((sum(idf.get(t, 0.0) for t in shared), authority.get(name, 0), name))
        return out

    candidates = overlaps()
    if candidates and all(score == 0.0 for score, _a, _n in candidates):
        candidates = [(float(len(qs & _tokens(scorable_row(row)))), authority.get(name, 0), name)
                      for name, row in rows if qs & _tokens(scorable_row(row))]
    scored = [c for c in candidates if c[0] > 0]
    if not scored:
        return []
    floor = max(s[0] for s in scored) * RELEVANCE_FLOOR
    scored = [s for s in scored if s[0] >= floor]
    _home = {name for name, row in rows if prefer_project and prefer_project in row_projects(row)}
    scored.sort(key=lambda s: (-s[0], s[2] not in _home, -s[1], s[2]))
    return [name for *_, name in scored[:k]]


def select_for_project(pages: list, project: str) -> list:
    """Pages whose `projects` include the current project."""
    from engram import schema as _schema
    hidden = set(_schema.never_surfaced())
    return [p for p in pages if project in p.projects and p.kind not in hidden]


ASK_TEXT_BUDGET_CHARS = 12000


def _budgeted(body: str) -> str:
    """A page's text, capped at `ASK_TEXT_BUDGET_CHARS` and SAYING SO when it was cut."""
    if len(body) <= ASK_TEXT_BUDGET_CHARS:
        return body
    return (body[:ASK_TEXT_BUDGET_CHARS]
            + f"\n\n… [truncated at {ASK_TEXT_BUDGET_CHARS:,} of {len(body):,} chars total — "
              f"read the page itself for the rest]")


@dataclass(frozen=True)


class AskResult:
    citations: list[str]
    bytes_read: int
    bodies: dict = field(default_factory=dict)
    #: the candidates ranked just after the places, at most `BEYOND`, in rank order. They are NOT cited and
    #: nothing of them is read here: the answer names their kinds and projects so the asker can narrow.
    beyond: list = field(default_factory=list)
    #: the page an ADDRESS named: nothing was searched, and `bodies[opened]` is the whole answer, ready to
    #: print. The page is among `citations` only when some of its text is in that answer (a secret's never is).
    opened: str = ""


def ask_frames(root: Path, query: str, k: int = 3) -> AskResult:
    """TIER 3 — `session-frame`s only."""
    store = Store(root)
    idx = store.index_path_for("frames")
    if not idx.exists():
        store.build_index()
    if not idx.exists():
        return AskResult(citations=[], bytes_read=0)
    text = idx.read_text(encoding="utf-8")
    names = select(text, query, k, {}, root=root)
    if not names:
        kw = store.keyword_index_path_for("frames")
        if kw.exists():
            text = kw.read_text(encoding="utf-8")
            names = select(text, query, k, {}, root=root)
    return AskResult(citations=names, bytes_read=len(text.encode("utf-8")))


def ask_threads(root: Path, query: str, k: int = 3) -> AskResult:
    """`thread`s only: the cross-session unit, reached explicitly."""
    store = Store(root)
    idx = store.index_path_for("threads")
    if not idx.exists():
        store.build_index()
    if not idx.exists():
        return AskResult(citations=[], bytes_read=0)
    text = idx.read_text(encoding="utf-8")
    names = select(text, query, k, {}, root=root)
    if not names:
        kw = store.keyword_index_path_for("threads")
        if kw.exists():
            text = kw.read_text(encoding="utf-8")
            names = select(text, query, k, {}, root=root)
    return AskResult(citations=names, bytes_read=len(text.encode("utf-8")))


def _authority_for_rows(store: Store, index_text: str) -> dict[str, int]:
    """The attest-derived authority weight for exactly the pages named in `index_text`."""
    names = {n for n, _row in _index_rows(index_text)}
    return {n: ATTEST_METHODS.get(a, 0) for n, a in store.authority_for(names).items()}


def _merge_tiers(first: list[str], second: list[str], k: int) -> list[str]:
    """Both tiers' results, tier 1 first, deduped, bounded by `k`."""
    return list(dict.fromkeys([*first, *second]))[:k]


#: An index ROW — `- [[name]] · projects — summary`. Anything else in the text (headers, blanks) is
#: structure and is kept as-is by the scope filter below.
def open_address(store, query: str) -> "AskResult | None":
    """`query` read as an ADDRESS — a page's exact name, optionally `#section`, `@item` and `:character` →
    what it names, OPENED. Anything else → `None`, and the caller searches.
    """
    from engram import opened, paths, schema
    addr = opened.parse(query)
    if addr is None:
        return None
    path = store.page_path(addr.page)
    if path is None:
        from engram import retire as _retire
        said = _retire.notice(store, addr.page)             # a name whose page was retired here says so, and why
        if said is None:
            return None
        return AskResult(citations=[], bytes_read=0, opened=addr.page, bodies={addr.page: f"{opened.NOT_OPENED_LEAD}{addr.page}]] — {said}"})
    declared = re.search(r"^kind:\s*(\S+)", paths.read_frontmatter(path), re.M)
    kind = declared.group(1) if declared else ""
    if not schema.opens_by_name(kind):
        if kind not in schema.TYPES:
            return None                         # a kind nobody declared: not opened, and searched as before
        return AskResult(citations=[], bytes_read=0, opened=addr.page, bodies={addr.page: (
            f"{opened.NOT_OPENED_LEAD}{addr.page}]] — a secret; `ask` never prints one. "
            "`engram secret list` names them; `engram secret run <name> -- <command>` uses one.\n")})
    text, delivered, read = opened.render(path, addr, kind, ASK_TEXT_BUDGET_CHARS)
    return AskResult(citations=[addr.page] if delivered else [], bytes_read=read, bodies={addr.page: text}, opened=addr.page)


_ROW_NAME = re.compile(r"^- \[\[([^\]]+)\]\]")


_HEX_ID = re.compile(r"\b[0-9a-f]{8,}\b")
_ISO_DATE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
_STAMPED_ARC = re.compile(r"^arc-(.+)-(\d{8})-\d{6}-[0-9a-f]{8}$")


def _named_pages(query: str, row_names: list[str]) -> list[str]:
    """The pages a question NAMES, in rule order: (a) a hex id of ≥ 8 chars ⇒ names ending `-<id8>`, the
    session suffix; (b) a `YYYY-MM-DD` with `arc`/`session` ⇒ the `arc-` rows stamped that day, narrowed
    to a project the question names; (c) `owed`/`superarc` + a named project ⇒ `superarc-<project>`.
    """
    q = query.lower()
    words = set(re.findall(r"[a-z0-9]+", q))
    out: list[str] = []
    for h in _HEX_ID.findall(q):
        out += [n for n in row_names if n.endswith("-" + h[:8])]
    if words & {"arc", "session"}:
        for y, m, d in _ISO_DATE.findall(q):
            day = [n for n in row_names if (mm := _STAMPED_ARC.match(n)) and mm.group(2) == f"{y}{m}{d}"]
            mine = [n for n in day if _STAMPED_ARC.match(n).group(1) in q]
            out += mine or day
    if words & {"owed", "superarc"}:
        projects = sorted((n[len("superarc-"):] for n in row_names if n.startswith("superarc-")), key=len, reverse=True)
        out += [f"superarc-{p}" for p in projects if p and p in q]
    return list(dict.fromkeys(out))


def scope_to_kinds(store: "Store", index_text: str, kinds) -> str:
    """Keep only the rows whose page is one of `kinds`. `None`/empty ⇒ unchanged."""
    if not kinds:
        return index_text
    wanted = frozenset(kinds)
    allowed = {p.name for p in store.index_entries() if (getattr(p, "kind", "") or "") in wanted}
    out = []
    for line in index_text.split("\n"):
        m = _ROW_NAME.match(line)
        if m is None or m.group(1) in allowed:
            out.append(line)
    return "\n".join(out)


#: the three project scopes that are not a project's name. `all` narrows nothing and is the default; `box`
#: is the pages scoped to this machine (`engram scope <page> box`); `here` is the asker's own project, resolved by
#: the caller (`cli.asked_project`), because the router does not know which folder a question was asked from.
PROJECT_ALL, PROJECT_BOX, PROJECT_HERE = "all", "box", "here"

#: how many of the candidates ranked just after an answer's places `ask` hands back, so the answer can say
#: where they are: the four most frequent kinds and projects among them.
BEYOND = 50
#: How the line that says where they are begins. One constant: the command prints it and the tool keeps it.
NARROW_LEAD = "  ↳ not it? "


def scope_to_project(store: "Store", index_text: str, project: str) -> str:
    """Keep only the rows filed under `project`; for `box`, the rows of pages scoped to this machine. Empty
    or `all` ⇒ unchanged.
    """
    if not project or project == PROJECT_ALL:
        return index_text
    if project == PROJECT_BOX:
        from engram.store import SCOPE_BOX
        on_box = {name for name, scope in store.scopes().items() if scope == SCOPE_BOX}
        keep = lambda name, row: name in on_box                                    # noqa: E731
    else:
        keep = lambda name, row: project in row_projects(row)                      # noqa: E731
    out = []
    for line in index_text.split("\n"):
        m = _ROW_NAME.match(line)
        if m is None or keep(m.group(1), line):
            out.append(line)
    return "\n".join(out)


def _with_pending_rows(store, index_text: str, kinds=None, *, namespaces) -> str:
    """The pages SAVED but not yet derived (`pending.pending_pages`) are read directly and given their row
    through the ONE row renderer (`store._index_row`), replacing any stale row for the same page; so the
    index lagging a save never reads as "nothing on that". A pending page has no keyword (tier-2) row
    until the drain runs: until then it is found by its lede — stated, not hidden.
    """
    from engram import pending as _pending
    from engram.store import _index_row, namespace_of, parse_page
    names = _pending.pending_pages(store.root)
    if not names:
        return index_text
    rows = []
    for n in names:
        try:
            page = parse_page(store.pages_dir / f"{n}.md")
        except (OSError, ValueError):
            continue                                   # silent-ok: renamed or removed since it was queued
        if kinds and page.kind not in set(kinds):
            continue
        if namespace_of(page.kind) not in namespaces:
            continue
        rows.append(_index_row(page))
    marks = tuple(f"[[{n}]]" for n in names)
    kept = [l for l in index_text.splitlines() if not any(m in l for m in marks)]
    return "\n".join(kept + rows)


def _without_gone_rows(store, text: str) -> str:
    """The keyword tier without the rows of pages that LEFT `pages/` and whose index row is still owed
    (retired, merged or renamed a moment ago). `_with_pending_rows` already does this for the first
    tier; this tier's rows are older than the queue, and it leads the answer.
    """
    from engram import pending as _pending
    gone = tuple(f"- [[{n}]]" for n in _pending.pending_pages(store.root) if not (store.pages_dir / f"{n}.md").exists())
    if not gone:
        return text
    return "\n".join(line for line in text.splitlines() if not line.startswith(gone))


def ask(root: Path, query: str, k: int = 3, kinds=None, *, text: bool = False, project: str = "") -> AskResult:
    """Index-first retrieval, in TWO TIERS: read `index.md`, select, read ONLY the selected pages."""
    store = Store(root)
    namespaces = store.searched_namespaces()
    if not all(store.index_path_for(ns).exists() for ns in namespaces):
        store.build_index()
    index_text = "\n".join(store.index_path_for(ns).read_text(encoding="utf-8") for ns in namespaces)
    # narrow WHAT COMPETES before anything is scored or read.
    index_text = scope_to_kinds(store, index_text, kinds)
    index_text = _with_pending_rows(store, index_text, kinds, namespaces=namespaces)   # a page saved a second ago is found
    index_text = scope_to_project(store, index_text, project)
    authority = _authority_for_rows(store, index_text)
    ranked = select(index_text, query, k + BEYOND, authority, root=root)   # the same ranking; the places are its head
    names = ranked[:k]

    bytes_read = len(index_text.encode("utf-8"))
    keyword_text = "\n".join(
        store.keyword_index_path_for(ns).read_text(encoding="utf-8")
        for ns in namespaces if store.keyword_index_path_for(ns).exists())
    keyword_text = scope_to_kinds(store, keyword_text, kinds)   # tier 2 obeys the same scope
    keyword_text = scope_to_project(store, keyword_text, project)
    keyword_text = _without_gone_rows(store, keyword_text)           # a page retired a second ago answers nothing
    if keyword_text:
        # Tier 2 introduces rows tier 1 never had. Their authority must be derived too, or a
        # keyword-only candidate would silently rank with authority 0 — a ranking change dressed
        # as an optimisation, which is the failure mode this whole change has to avoid.
        authority = {**authority, **_authority_for_rows(store, keyword_text)}
        led = select(keyword_text, query, k + BEYOND, authority, root=root)
        names = _merge_tiers(led[:k], names, k)
        ranked = [*led, *ranked]
        bytes_read += len(keyword_text.encode("utf-8"))  # the miss pays for its own second read
    # A page the question NAMES leads: a session id, an arc's date, `owed` + a project. Candidates come from
    # the index rows already read (both tiers), so only pages `ask` may return, at no extra I/O.
    _rows = [m.group(1) for ln in (index_text + "\n" + (keyword_text or "")).split("\n") if (m := _ROW_NAME.match(ln))]
    names = list(dict.fromkeys([*_named_pages(query, _rows)[:k], *names]))[:k]
    read_targets = names  # index-first: read ONLY the selected pages, not the whole store
    bodies: dict[str, str] = {}
    for name in read_targets:
        page = store.pages_dir / f"{name}.md"
        if page.exists():
            raw = page.read_bytes()
            bytes_read += len(raw)
            if text:
                bodies[name] = _budgeted(raw.decode("utf-8", "replace"))
    beyond = [n for n in dict.fromkeys(ranked) if n not in names][:BEYOND]
    return AskResult(citations=names, bytes_read=bytes_read, bodies=bodies, beyond=beyond)
