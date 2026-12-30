"""The page store — the substrate and its DERIVED index."""
from __future__ import annotations


import math
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from engram import schema as _schema
from engram.chain import content_hash
from engram.paths import atomic_write, atomic_write_stream, partial_path  # their one home
from engram.termtable import TermTable

_WIKILINK = re.compile(r"\[\[([a-z0-9][a-z0-9-]*)\]\]")

ATTEST_METHODS = {"tested": 6, "traced": 5, "maker-confirmed": 4, "observed": 3,
                  "cross-ref": 2, "inferred-self": 1}

assert len(set(ATTEST_METHODS.values())) == len(ATTEST_METHODS), \
    "attest weights must be unique — _derived_axes inverts this mapping to name the method"


_ACTR: dict[str, tuple[str, str]] = _schema.actr_map()   # ONE home — see engram/schema.py

#: The retrieval buckets. `ask` searches a subset of these; the advisor picks per checkpoint.
#: DERIVED from the schema, so adding a type cannot leave its namespace undeclared.
NAMESPACES = tuple(dict.fromkeys(ns for _a, ns in _ACTR.values()))

UNSEARCHED = ("episodes", "secrets", "substrate", "frames", "threads")

_ACTR_LABEL = {
    "declarative": "declarative — what we know",
    "procedural": "procedural — how to do it",
    "episodic": "episodic — what happened",
    "prospective": "prospective — worth reconsidering",
}


def actr_label(namespace: str) -> str:
    """A namespace's description, DERIVED via its ACT-R type rather than restated."""
    kind = next(k for k, (_type, ns) in _ACTR.items() if ns == namespace)
    return _ACTR_LABEL[actr_type_of(kind)]


def actr_type_of(kind: str) -> str:
    """The ACT-R type of a page kind — WHY it lives where it does."""
    try:
        return _ACTR[kind][0]
    except KeyError:
        raise KeyError(
            f"kind {kind!r} has no ACT-R type. Add it to `_ACTR` deliberately — a default would file "
            f"it somewhere plausible and nobody would notice it was wrong.") from None


_PRODUCT_RUN = False


def declare_product_run() -> None:
    """Mark this process as the product. Called by `cli.main()` and nowhere else."""
    global _PRODUCT_RUN
    _PRODUCT_RUN = True


def guard_live_write(root, *, spend: bool = False) -> None:
    """"""
    if _PRODUCT_RUN:
        return
    try:
        from engram.config import default_store
        if Path(root).resolve() != default_store().resolve():
            return                      # a fixture, a scratch copy, an export — always writable
    except Exception as exc:            # noqa: BLE001 — a guard that cannot resolve must not block a WRITE
        if spend:
            raise RuntimeError(
                f"refusing a model call from a process that is not the product: the configured store cannot be "
                f"resolved ({type(exc).__name__}: {exc}), so whether this call bills the LIVE store is unknown "
                f". Fix the configuration, bill `llm.harness_store()`, or run through `engram <cmd>`.") from exc
        return
    raise RuntimeError(
        "refusing to write the LIVE store from a process that is not the product — a page, a graph edge, "
        "or a model call billed to its telemetry. This is the guard for exploratory "
        "code that did not think it was writing anywhere important: a stray call once wrote a false `answers` "
        "edge into the real context graph, and a script import once billed 6 paid calls to it. Use a tmp "
        "store (a harness bills `llm.harness_store()`), or run through `engram <cmd>`.")


LEGACY_NAMESPACES: dict[str, str] = {
    # Retired, the context graph replaced it; then the Type was deleted outright.
    "frame": "knowledge",
}


def namespace_of(kind: str) -> str:
    """The retrieval namespace of a page kind. Raises on an unknown kind, by design."""
    try:
        return _ACTR[kind][1]
    except KeyError:
        pass
    if kind in LEGACY_NAMESPACES:
        return LEGACY_NAMESPACES[kind]
    raise KeyError(
        f"kind {kind!r} has no namespace. Add it to `_ACTR` deliberately — a default would file "
        f"it somewhere plausible and nobody would notice it was wrong. If this kind was DELETED and "
        f"old pages still carry it, add it to `LEGACY_NAMESPACES` with the decision that removed "
        f"it — reading old data and authoring new data are different questions.") from None


def _index_row(page: "Page") -> str:
    """ONE definition of an index row. Tier 1 and tier 2 must render it identically — two renderings of the
    same row is how a fallback tier silently stops matching what the hot tier promised.
    """
    return f"- [[{page.name}]] · {', '.join(page.projects)} — {page.summary}"


#: The `· projects —` segment of an index row: metadata, never content.
_ROW_PROJECTS = re.compile(r"\]\]\s*·\s*.*?\s*—")


def row_projects(row: str) -> set[str]:
    """The projects an index row declares — for FILTERING and ORDERING, never for relevance."""
    m = _ROW_PROJECTS.search(row)
    if not m:
        return set()
    inner = m.group(0)[2:-1].strip().lstrip("·").strip()
    return {x.strip() for x in inner.split(",") if x.strip()}


def scorable_row(row: str) -> str:
    """An index row with its PROJECTS segment removed — what relevance may be scored against."""
    return _ROW_PROJECTS.sub("]] —", row, count=1)


def _hot_rank(page: "Page") -> tuple:
    """Who earns a place on the expensive shelf. Higher sorts first."""
    return (
        page.used,
        1 if page.verified == "attested" else 0,
        1 if page.source_authority == "traced" else 0,
        page.verified_claim or "",
        page.name,                     # total order ⇒ an index build is deterministic
    )


def _open_thread_of(page: "Page") -> list[str] | None:
    """`[problem, why]` when `page` is an UNRESOLVED session-frame, else `None` — the ONE derivation."""
    if page.kind != "session-frame":
        return None
    try:
        slots = _schema.parse_slots("session-frame", page.raw)
    except Exception as exc:                    # noqa: BLE001 — one unreadable frame may never cost the rebuild
        from engram import logs as _logs
        _logs.swallowed("store", f"reading the open thread of {page.name}", exc, advisory=True)
        return None
    problem = (slots.get("problem") or "").strip()
    oc = (slots.get("outcome") or "").strip()
    why = oc.split(":", 1)[1].strip() if oc.lower().startswith("unresolved:") else ""
    return [problem, why] if problem and why else None


#: The version of the cite-pairs fold's step — a new one refuses every checkpoint the old step wrote (`Chain.fold`).
_CITE_PAIRS_FOLD = "1"


def _cite_pairs_step(state: dict, ev) -> dict:
    r"""`{page\x1fquery-half: 0}` — every raw cite pair, first-seen order. Neither half holds `SEP`: a page
    name never holds a control character (`rename._SEP` relies on it) and the query half is the field
    before the first `SEP` — so `partition` splits the key back exactly.
    """
    if ev.kind == "cite":
        from engram import cites as _cites
        state.setdefault(f"{ev.page}{_cites.SEP}{_cites.query_of(ev.content_hash)}", 0)
    return state


#: the fold that says whether the `used` axis can have changed: a count of `cite` events and a running hash of
#: `rename` events, the only two kinds `_cite_counts` reads. Bump the version when the step changes.
_USED_INPUTS_FOLD = "1"


def _used_inputs_step(state: dict, ev) -> dict:
    """`{"c": cite events seen, "r": hash of every rename so far}` — small and JSON-native (`Chain.fold`).
    A `verify` seal, an advisor event or a work claim moves NEITHER, so the `used` group is held across
    them: before, the group was stamped on the `log` file's bytes, and since every save seals on `log`
    every save re-derived every page's cite count. Any new cite or rename moves the stamp — the safe
    direction: a spare re-derivation, never a stale count.
    """
    if ev.kind == "cite":
        state["c"] = state.get("c", 0) + 1
    else:
        from engram import rename as _rename
        if ev.kind == _rename.RENAME_KIND:
            state["r"] = content_hash(f"{state.get('r', '')}\n{ev.page}")
    return state


def _within_hot_budget(pages: list["Page"], budget: int) -> list["Page"]:
    """The pages that fit the hot index, best-evidenced first. `budget <= 0` ⇒ all of them."""
    if budget <= 0:
        return pages
    chosen, used = [], 0
    for page in sorted(pages, key=_hot_rank, reverse=True):
        cost = len(_index_row(page).encode("utf-8")) + 1
        if used + cost > budget:
            continue          # skip, never break: a shorter row further down may still fit
        chosen.append(page)
        used += cost
    return chosen


#: a page's scope. `project` is the default and means exactly what `projects:` says; `box` and `host:<name>`
#: widen where it applies. The one home of the vocabulary: writers validate against it, readers use it.
SCOPE_PROJECT = "project"
SCOPE_BOX = "box"
SCOPE_HOST_PREFIX = "host:"
_HOST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def is_scope(value: str) -> bool:
    """Is `value` in the scope vocabulary? `project`, `box`, or `host:<name>` with a plain host name."""
    if value in (SCOPE_PROJECT, SCOPE_BOX):
        return True
    return value.startswith(SCOPE_HOST_PREFIX) and bool(_HOST_NAME.fullmatch(value[len(SCOPE_HOST_PREFIX):]))


@dataclass(frozen=True)
class Page:
    """One durable, reusable thing. `summary` and `links` are derived from the file."""

    name: str
    kind: str
    projects: list[str]
    #: the DERIVED verification state: `unattested` · `attested` · `stale` — filled by
    #: `Store.pages()` from the `attest` chain, NOT the frontmatter (which is retired as truth).
    verified: str
    #: the raw frontmatter `verified:` date — a LEGACY claim / provenance date, no longer trusted as
    #: truth; kept only for the migration confab check + OKF timestamp.
    verified_claim: str
    source_authority: str
    used: int
    summary: str
    session: str = ""
    contexts: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)
    #: The whole-file seal identity, computed when the page was parsed. Stored
    #: instead of the text it was computed from: hashing reads every byte once, and keeping those
    #: bytes for 1,014 pages is what blew the daemon's memory cap.
    content: str = ""

    @property
    def raw(self) -> str:
        """The whole file — frontmatter + body — read from disk ON ACCESS."""
        if self._raw is not None:
            return self._raw
        if self.path is None:
            return ""
        try:
            return self.path.read_text(encoding="utf-8")
        except OSError as exc:                       # a page deleted under us is not a crash
            from engram import logs as _logs
            _logs.swallowed("store", f"reading {self.path}", exc)
            return ""

    @property
    def body(self) -> str:
        """The page below its frontmatter — DERIVED from `raw`, never stored beside it."""
        return _split_frontmatter(self.raw)[1]

    @property
    def lede(self) -> str:
        """`body[:LEDE_CHARS]`, read from the HEAD of the file. 🚨 The full walk took every lede as `body[:…]`,
        which reads the page WHOLE (6,391 reads, 2.1 GB, transcripts and 26 MB frames) to keep 1,000
        characters; the rebuild's own `row_ms` went 66–74 s → 109–118 s. A page held in memory answers from
        it.
        """
        if self._raw is not None or self.path is None:
            return self.body[:LEDE_CHARS]
        try:
            return _body_head(self.path)
        except OSError as exc:                       # a page deleted under us is not a crash
            from engram import logs as _logs
            _logs.swallowed("store", f"reading the lede of {self.path}", exc)
            return ""

    @property
    def status(self) -> str:
        """The author-facing lifecycle state — `provisional` · `confirmed` · `decayed`."""
        return _schema.lifecycle(self.verified)

    @property
    def namespace(self) -> str:
        """DERIVED from `kind` — never a second stored copy, which would drift."""
        return namespace_of(self.kind)

    path: Path | None = None
    #: An in-memory override for a Page with no file behind it (merge, tests). `None` means
    #: *read from `path`* — the normal case, and the one that keeps the walk cheap.
    _raw: str | None = None


#: how much of a page's body `authoring.find_duplicate` compares against: `body[:LEDE_CHARS]`. One home.
LEDE_CHARS = 1000


#: how much a head read takes at a time; the read stops as soon as the lede is known.
_LEDE_CHUNK = 64 * 1024


def _body_head(path: Path) -> str:
    """`_split_frontmatter(path.read_text())[1][:LEDE_CHARS]` WITHOUT reading the file whole."""
    head = ""
    with path.open(encoding="utf-8") as fh:
        while True:
            piece = fh.read(_LEDE_CHUNK)
            eof = not piece
            head += piece
            if len(head) < 3 and not eof:
                continue
            if not head.startswith("---"):
                if len(head) >= LEDE_CHARS or eof:
                    return head[:LEDE_CHARS]
                continue
            end = head.find("\n---", 3)
            if end == -1:
                if eof:
                    return head[:LEDE_CHARS]             # never closed: the whole text is the body
                continue
            rest = head[end + 4:]
            stripped = rest.lstrip("\n")
            # Enough is known once the body has LEDE_CHARS characters past its leading newlines — or the file ended.
            # A head that is ALL newlines past the marker may still grow, so it is not enough.
            if eof or len(stripped) >= LEDE_CHARS:
                return stripped[:LEDE_CHARS]


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Return (frontmatter dict, body). No frontmatter ⇒ ({}, whole text)."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    fm_block = text[3:end].strip("\n")
    body = text[end + 4:].lstrip("\n")
    fm: dict[str, str] = {}
    for line in fm_block.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()
    return fm, body


def _parse_list(raw: str) -> list[str]:
    """"""
    raw = raw.strip().strip("[]")
    return [item.strip() for item in raw.split(",") if item.strip()]


def projects_of(fm: dict[str, str]) -> list[str]:
    """The projects a page is filed under, from its parsed frontmatter — THE reading (`parse_page` uses
    it).
    """
    return _parse_list(fm.get("projects", ""))


def frontmatter_of(path: Path) -> dict[str, str]:
    """A page's frontmatter as `parse_page` parses it, without opening the page's body or a parse cache."""
    from engram import paths as _paths
    return _split_frontmatter(_paths.read_frontmatter(path))[0]


LEDE_SCAN_BYTES = 4096


def _lede_head(body: str) -> str:
    """The prefix a lede may read, cut back to a line boundary so no half-line is ever matched."""
    if len(body) <= LEDE_SCAN_BYTES:
        return body
    head = body[:LEDE_SCAN_BYTES]
    nl = head.rfind("\n")
    return head[:nl + 1] if nl != -1 else head


#: Notices this codebase writes at the top of a transcript page. They are DECLARED strings, matched
#: as such — never scored for informativeness.
_BANNER = __import__("re").compile(
    r"Auto-digest of a|source sealed|provenance [0-9a-f]{6}|credential-shaped value\(s\) REDACTED|"
    r"PROSE ONLY|recorded VERBATIM from the hooks|RAW MATERIAL that", __import__("re").I)


def _lede(body: str, limit: int = 140, kind: str = "") -> str:
    """The one-line summary for the index — `_lede_of` over a body held as text."""
    return _lede_of(_lede_head(body), len(body) <= LEDE_SCAN_BYTES, lambda: _first_plain(body.splitlines()),
                    limit, kind)


def _first_plain(lines) -> str:
    """The first non-empty, non-heading line, stripped — `""` when there is none."""
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#"):
            return s
    return ""


def _lede_of(head: str, short: bool, first_plain, limit: int = 140, kind: str = "") -> str:
    """The one-line summary for the index: first non-empty, non-heading line of the body."""
    if kind:
        from engram import schema as _schema
        t = _schema.TYPES.get(kind)
        # the INDEX LEDE, which is not always the CARD FACE. `lede_slot` falls back to
        # `card_slot`, so only a kind whose two faces genuinely differ has to declare anything.
        face = (getattr(t, "lede_slot", "") or getattr(t, "card_slot", "")) if t else ""
        if face:
            import re as _re
            _label = r"[ _]".join(_re.escape(part) for part in face.split("_"))
            m = _re.search(rf"^[\s>]*(?:\*\*)?{_label}(?:\*\*)?\s*:\s*\**\s*(.+)$",
                           head, _re.I | _re.M)
            if m:
                return _complete(m.group(1).strip(), limit)
    if kind == "discussion":
        import re as _re
        from engram import naming as _naming
        m = _re.search(r"^#\s+(?:Session|Discussion)\s*[—-]\s*(.+)$", head, _re.M)
        if m and len(m.group(1).strip()) >= 25 and not _naming.is_filler(m.group(1)):
            return _complete(m.group(1).strip(), limit)
        for line in head.splitlines():
            t = line.strip().lstrip("> ").strip()
            if not t or t.startswith("#"):
                continue
            if _BANNER.search(t) or _naming.is_filler(t):
                continue
            t = _re.sub(r"^(?:\*\*)?(?:FACT|CLAIM|DECISION|FIX|WHY)(?:\*\*)?\s*:\s*", "", t, flags=_re.I)
            t = t.lstrip("- ").replace("**", "").strip()
            if len(t) >= 25:
                return _complete(t, limit)

    # Bounded for the same reason, and it is not only the scan: `body.splitlines()` MATERIALISES every
    # line of a 35 MB transcript to read the first one. The full body stays as a fallback for the rare
    # page whose head is entirely blank or headings, so nothing that had a lede loses it.
    for line in head.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return _complete(line, limit)
    if short:
        return ""
    first = first_plain()
    return _complete(first, limit) if first else ""


def _complete(text: str, limit: int = 0) -> str:
    """The COMPLETE first sentence of `text`. Never cut to a length."""
    from engram import naming as _naming
    return _naming.first_sentence(text)


MAX_ROW_KEYWORDS = 12

#: how many terms of the QUESTIONS asked of a page (its contexts' prose) its tier-2 row may carry. Bounded
#: like the body keywords, which is what keeps a page's question vocabulary from becoming a merged word bag.
MAX_ASK_KEYWORDS = 8

#: A keyword must be at least this long. Short tokens are overwhelmingly syntax (`def`, `for`, `let`)
#: and would burn the row budget without ever discriminating between pages.
_MIN_KEYWORD_LEN = 5

#: A term appearing in more than this FRACTION of pages is not distinctive — it cannot separate one
#: page from another, so spending a row slot on it is pure cost. This is the cheap, honest stand-in
#: for idf, applied where it matters most: what we choose to index.
_MAX_DOC_FRACTION = 0.20

_WORD = re.compile(r"[a-z][a-z0-9-]{2,}")

DATA_RUN_MIN = 200
_DATA_RUN = re.compile(r"[A-Za-z0-9+/=_-]{%d,}" % DATA_RUN_MIN)

#: the rule `_words` applies, as a number the stored term counts carry (`Store._term_counts_for`): counts
#: written under another rule, or under none (a file from before the number existed), are counted again.
WORD_RULE = 2


def _words(text: str) -> list[str]:
    """Every word-shaped piece of `text`, lowercased: THE ONE tokenisation (`_terms`, `_term_counts` and
    `_term_counts_of` all count these). A run of encoded data, `DATA_RUN_MIN` characters or longer,
    holds none.
    """
    if len(text) >= DATA_RUN_MIN:
        text = _DATA_RUN.sub(" ", text)
    return _WORD.findall(text.lower())


def _terms(text: str) -> set[str]:
    """Candidate index terms in `text` — lowercase words of usable length."""
    return {w for w in _words(text) if len(w) >= _MIN_KEYWORD_LEN}


def _term_counts(text: str) -> dict[str, int]:
    """How often each candidate term occurs — the `tf` half of the ranking."""
    counts: dict[str, int] = {}
    for word in _words(text):
        if len(word) >= _MIN_KEYWORD_LEN:
            counts[word] = counts.get(word, 0) + 1
    return counts


_JSON_BATCH = 10_000


def _sorted_json_chunks(rec: dict):
    """`json.dumps(rec, sort_keys=True)`, as a stream of chunks."""
    import json as _json
    yield "{"
    for i, k in enumerate(sorted(rec)):
        v = rec[k]
        yield ("" if i == 0 else ", ") + _json.dumps(k) + ": "
        if isinstance(v, TermTable):
            yield "{"
            batch: dict = {}
            first = True
            for term, count in v.sorted_items():
                batch[term] = count
                if len(batch) == _JSON_BATCH:
                    yield ("" if first else ", ") + _json.dumps(batch, sort_keys=True)[1:-1]
                    batch, first = {}, False
            if batch:
                yield ("" if first else ", ") + _json.dumps(batch, sort_keys=True)[1:-1]
            yield "}"
        elif isinstance(v, dict) and v:
            keys = sorted(v)
            yield "{"
            for b in range(0, len(keys), _JSON_BATCH):
                part = _json.dumps({kk: v[kk] for kk in keys[b:b + _JSON_BATCH]}, sort_keys=True)
                yield ("" if b == 0 else ", ") + part[1:-1]
            yield "}"
        else:
            yield _json.dumps(v, sort_keys=True)
    yield "}"


def _term_counts_of(path: Path) -> dict[str, int]:
    """`_term_counts` of a page's body, read as a line stream: `_WORD` cannot match a newline, so counting
    each lowercased line gives the counts of the whole body — without the body, its lowercased copy and
    its word list held at once.
    """
    counts: dict[str, int] = {}

    def _count(piece: str) -> None:
        for word in _words(piece):
            if len(word) >= _MIN_KEYWORD_LEN:
                counts[word] = counts.get(word, 0) + 1
    _stream_page(path, _count)
    return counts


def _document_frequencies(pages: list["Page"]) -> dict[str, int]:
    """How many pages each term appears in — the corpus statistic that decides distinctiveness."""
    freq: dict[str, int] = {}
    for page in pages:
        for term in _terms(page.body):
            freq[term] = freq.get(term, 0) + 1
    return freq


def _row_keywords(page: "Page", doc_freq: dict[str, int], total: int,
                  counts: dict[str, int] | None = None) -> list[str]:
    """The distinctive body terms worth adding to `page`'s index row — `_row_keywords_ranked`'s terms."""
    return _row_keywords_ranked(page, doc_freq, total, counts)[0]


def _row_keywords_ranked(page: "Page", doc_freq: dict[str, int], total: int,
                         counts: dict[str, int] | None = None) -> "tuple[list[str], list | None]":
    """`(terms, twelfth)` — the distinctive body terms worth adding to `page`'s index row, and the sort key
    `[-score, term]` of the LAST one when all `MAX_ROW_KEYWORDS` slots are filled (`None` when fewer
    candidates exist). 🔑 The ONE definition; the key is what lets a later build prove a moved term
    cannot enter the row.
    """
    summary_terms = _terms(page.summary) | _terms(page.name.replace("-", " "))
    cutoff = max(1, int(total * _MAX_DOC_FRACTION)) if total else 1
    counts = _term_counts(page.body) if counts is None else counts
    scored = [
        (tf * math.log((total + 1) / (doc_freq.get(term, 0) + 1)), term)
        for term, tf in counts.items()
        if term not in summary_terms and doc_freq.get(term, 0) <= cutoff
    ]
    scored.sort(key=lambda s: (-s[0], s[1]))       # best score first, then stable by name
    top = scored[:MAX_ROW_KEYWORDS]
    return [term for _score, term in top], ([-top[-1][0], top[-1][1]] if len(top) == MAX_ROW_KEYWORDS else None)


def _own_counts(table: "TermTable", page: "Page", counts: dict) -> dict:
    """How many unsearched pages hold each term the ranking of `page`'s row LOOKS UP, fetched from the
    on-disk table in one go: the page's own terms (`_row_keywords_ranked`) and the terms of the
    questions asked of it (`_row_ask_keywords_ranked`). The answer refuses any other term
    (`termtable.OwnCounts`), so a lookup added to either ranking without its terms here fails the build
    instead of reading as *in no page*.
    """
    asked = set(counts)
    for ask in page.contexts or ():
        asked |= _terms(ask)
    return table.of(asked)


def _row_ask_keywords(page: "Page", doc_freq: dict[str, int], total: int, taken: set[str]) -> list[str]:
    """The terms of the questions asked of `page` worth adding to its tier-2 row:
    `_row_ask_keywords_ranked`'s.
    """
    return _row_ask_keywords_ranked(page, doc_freq, total, taken)[0]


def _row_ask_keywords_ranked(page: "Page", doc_freq: dict[str, int], total: int,
                             taken: set[str]) -> "tuple[list[str], list[str] | None]":
    """The terms of the QUESTIONS asked of `page` (its contexts' prose, `Page.contexts`) worth adding to
    its tier-2 row: not already in the row (`taken`), not above the distinctiveness cutoff, ranked by
    how many of the page's contexts use the term (askers agreeing) and then by idf; at most
    `MAX_ASK_KEYWORDS`.
    """
    if not page.contexts:
        return [], None
    cutoff = max(1, int(total * _MAX_DOC_FRACTION)) if total else 1
    agree: dict[str, int] = {}
    for ask in page.contexts:
        for term in _terms(ask):
            agree[term] = agree.get(term, 0) + 1
    scored = sorted((-n, -math.log((total + 1) / (doc_freq.get(t, 0) + 1)), t) for t, n in agree.items()
                    if t not in taken and doc_freq.get(t, 0) <= cutoff)
    # and every candidate term — the set a moved document frequency must miss for the asks to stand
    return [t for _n, _idf, t in scored[:MAX_ASK_KEYWORDS]], sorted(agree)


_PARSED: dict[str, tuple[int, int, "Page"]] = {}

_PARSE_DIR = ".parsed"
#: bumped whenever what a parse DERIVES changes (2: complete summaries). A sidecar from another version is
#: re-parsed, never served, so a new derivation reaches pages parsed before it — not only pages edited since.
PARSE_VERSION = 2

#: An INSTRUMENT, not state: `build_index` reads the delta to report how many pages it actually had
#: to open. Kept module-level because `parse_page` is a free function three layers below the caller
#: that wants the number, and threading a counter through would change four signatures to measure one.
_PARSE_COUNTS: dict[str, int] = {"disk": 0}


def _forget_parses_in_memory() -> None:
    """Drop the in-process layer only — what a page parse costs in a brand-new process."""
    _PARSED.clear()


def _forget_parses(root: Path) -> None:
    """Drop EVERY layer for `root`: the state of a store nothing has ever parsed."""
    import shutil
    _PARSED.clear()
    shutil.rmtree(Path(root) / _PARSE_DIR, ignore_errors=True)
    _drop_ledger(root)


def _drop_ledger(root: Path) -> None:
    """Delete the index ledger (a directory of shards) — the next build walks everything. Also the
    single-file ledger of version 8, so a store indexed before the ledger was sharded is never read
    through it.
    """
    import shutil
    shutil.rmtree(Path(root) / Store._LEDGER, ignore_errors=True)
    (Path(root) / Store._LEDGER_V8).unlink(missing_ok=True)


def _files_under(base: Path, root: Path | None = None) -> list[str]:
    """`<path> <mtime_ns> <size>` for every file below `base`, sorted — a freshness fingerprint's input."""
    out: list[str] = []
    stack = [str(base)]
    # a path `scandir` yields under `base` is `base`-joined, so under `root` it starts with `root` + `os.sep`: a
    # prefix SLICE names it exactly as `relpath` would, without normalising both paths per file (0.161 s → 0.010 s over
    # 11,859 pages). Any path the prefix does not cover falls back to `relpath`, so the output is identical in every case.
    if root is not None:
        _prefix = os.path.join(str(root), "")
        _cut = len(_prefix)
        rel = lambda p: p[_cut:] if p.startswith(_prefix) else os.path.relpath(p, root)   # noqa: E731
    else:
        rel = lambda p: p                                                                # noqa: E731
    while stack:
        here = stack.pop()
        try:
            entries = os.scandir(here)
        except OSError:                         # vanished mid-walk: a change, never an absence
            out.append(f"{rel(here)}\x1egone")
            continue
        with entries:
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                        continue
                    if not e.is_file():
                        continue
                    st = e.stat()
                except OSError:                 # vanished mid-walk: a change, never an absence
                    out.append(f"{rel(e.path)}\x1egone")
                    continue
                out.append(f"{rel(e.path)}\x1e{st.st_mtime_ns}\x1e{st.st_size}")
    out.sort()
    return out


def _parse_sidecar(path: Path, st) -> "Page | None":
    """The page as last parsed, if the file has not moved since. `None` ⇒ parse it."""
    import json as _json
    try:
        raw = _json.loads((path.parent.parent / _PARSE_DIR / f"{path.stem}.json")
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if raw.get("m") != st.st_mtime_ns or raw.get("s") != st.st_size or raw.get("pv") != PARSE_VERSION:
        return None
    try:
        return Page(name=raw["name"], kind=raw["kind"], projects=list(raw["projects"]),
                    verified="", verified_claim=raw["verified_claim"],
                    source_authority=raw["source_authority"], used=0,
                    summary=raw["summary"], session=raw["session"], contexts=[], links=list(raw["links"]),
                    commits=list(raw["commits"]), path=path, content=raw["content"])
    except (KeyError, TypeError):
        return None                 # an older or corrupt shape degrades to parsing, never to wrong


def _write_parse_sidecar(path: Path, st, page: "Page") -> None:
    """Persist what the file determines. A failure costs SPEED, never truth."""
    import json as _json
    try:
        d = path.parent.parent / _PARSE_DIR
        d.mkdir(parents=True, exist_ok=True)
        atomic_write(d / f"{path.stem}.json", _json.dumps(
            {"m": st.st_mtime_ns, "s": st.st_size, "pv": PARSE_VERSION, "name": page.name, "kind": page.kind,
             "projects": list(page.projects), "verified_claim": page.verified_claim,
             "source_authority": page.source_authority, "summary": page.summary,
             "session": page.session, "links": list(page.links), "commits": list(page.commits),
             "content": page.content}, sort_keys=True))
    except (OSError, TypeError, ValueError) as exc:   # silent-ok: derived state, see the docstring
        _ = exc


def _stream_page(path: Path, on_body) -> tuple[dict[str, str], str]:
    """Read a page as a TEXT-MODE line stream: `(frontmatter, content hash)`, each BODY piece handed to
    `on_body`. Never holds the page as one string.
    """
    import hashlib
    h = hashlib.sha256()
    fm: dict[str, str] = {}
    head = ""
    in_body = False
    strip = False

    def _body(piece: str) -> None:
        nonlocal strip
        if strip:
            piece = piece.lstrip("\n")
            if not piece:
                return
            strip = False
        on_body(piece)

    with path.open(encoding="utf-8") as fh:
        for line in fh:
            h.update(line.encode("utf-8"))
            if in_body:
                _body(line)
                continue
            head += line
            if len(head) >= 3 and not head.startswith("---"):
                in_body = True                       # no frontmatter: the whole text is the body
                _body(head)
                continue
            end = head.find("\n---", 3) if head.startswith("---") else -1
            if end != -1:
                fm, _rest = _split_frontmatter(head[:end + 4])[0], head[end + 4:]
                in_body, strip = True, True
                _body(_rest)
    if not in_body and head:
        _body(head)                                  # never closed, or too short: the whole text is the body
    return fm, h.hexdigest()


def _scan_page(path: Path):
    """`(frontmatter, lede head, body is short, first plain line, links, content hash)` off a page streamed
    from disk — what `parse_page` reads, without the page held whole.
    """
    prefix: list[str] = []
    n = 0
    links: set[str] = set()
    first = [""]

    def _take(piece: str) -> None:
        nonlocal n
        if n <= LEDE_SCAN_BYTES:
            prefix.append(piece[:LEDE_SCAN_BYTES + 1 - n])
            n += len(prefix[-1])
        links.update(_WIKILINK.findall(piece))
        if not first[0]:
            first[0] = _first_plain(piece.splitlines())

    fm, content = _stream_page(path, _take)
    body_head = "".join(prefix)
    return fm, _lede_head(body_head), len(body_head) <= LEDE_SCAN_BYTES, first[0], links, content


def parse_page(path: Path) -> Page:
    try:
        st: os.stat_result | None = path.stat()
    except OSError:
        st = None            # unreadable: fall through and let the read below raise the real error
    if st is not None:
        hit = _PARSED.get(str(path))
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2]
        # 🔑 …and then the DISK, because every writer is a fresh process and the dict above is cold
        # for all of them. Same `(mtime_ns, size)` identity, so a changed file cannot match its own
        # old record and staleness stays impossible by construction.
        cached = _parse_sidecar(path, st)
        if cached is not None:
            _PARSED[str(path)] = (st.st_mtime_ns, st.st_size, cached)
            return cached

    _PARSE_COUNTS["disk"] += 1        # instrument: this page had to be OPENED
    # STREAMED: frontmatter, lede, links and the seal hash, never the page as one string.
    fm, _head, _short, _first, _links, _content = _scan_page(path)
    page = Page(
        name=fm.get("name") or path.stem,
        kind=fm.get("kind", ""),
        projects=projects_of(fm),
        # `verified` (the derived STATE) is filled by Store.pages() from the attest chain — never here.
        verified="",
        verified_claim=fm.get("verified", ""),
        source_authority=fm.get("source_authority", ""),
        # `used` is NEVER read from the file — it is a live-derived axis,
        # filled by Store.pages() from the log's `cite` events. A stored count is the 0.333-zombie.
        used=0,
        summary=_lede_of(_head, _short, lambda: _first, kind=fm.get('kind', '')),
        # the session that WROTE this page, straight off the frontmatter — the one home for the
        # fact (`arc._pages_of_session` reads it there too). Absent on most kinds, and `""` says exactly that.
        session=fm.get("session", ""),
        # Frontmatter is no longer a source of contexts: that reader was deleted. `pages()` fills this from the
        # context store — the one home — so a page parsed on its own honestly reports none.
        contexts=[],
        links=sorted((_links | set(_parse_list(fm.get("links", "")))) - {fm.get("name") or path.stem}),
        commits=_parse_list(fm.get("commits", "")),
        path=path,
        content=_content,
    )
    if st is not None:
        _PARSED[str(path)] = (st.st_mtime_ns, st.st_size, page)
        _write_parse_sidecar(path, st, page)
    return page


def _sidecar_verdicts(fast: dict, hash_of) -> dict[str, tuple[str, str]]:
    """`{name: (verified_state, source_authority)}` from `axes.axes_of`'s `(best, ever)` — the ONE verdict
    rule.
    """
    w2m = {v: k for k, v in ATTEST_METHODS.items()}
    out: dict[str, tuple[str, str]] = {}
    for name, (best, ever) in fast.items():
        w = best.get(hash_of(name), 0) if best else 0
        out[name] = ("attested", w2m[w]) if w >= 2 else ("stale" if ever else "unattested", "inferred")
    return out


def page_hash(page: Page) -> str:
    """The whole-file seal identity of a page: frontmatter + body together."""
    return page.content or content_hash(page.raw)


REBUILD_EVENT = "index-rebuild"
#: what bringing the duplicate check's index up to date cost THIS index build, in CPU ms, with what it did.
#: Its own event, never folded into `row_ms`: that is the row pass alone, and its budget must keep meaning the row pass.
#: The decision's reversal condition ("the sync's cost on the build mattering") is this number.
DEDUP_SYNC_EVENT = "dedup-sync"

class Store:
    """The private page store rooted at `root/` (holds `pages/`, `index.md`, `log.md`)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.pages_dir = self.root / "pages"
        #: `(name, why)` for every page file the last walk could NOT classify and therefore EXCLUDED.
        #: Filled by `_admit`; read by `quality._unreadable_pages` so a skip is
        #: never silent. Reset at the start of every walk, so it describes THIS walk, not history.
        self.unreadable: list[tuple[str, str]] = []
        self.index_dir = self.root
        self.log_path = self.root / "log.jsonl"
        self.chains_dir = self.root / "chains"

    def index_path_for(self, namespace: str) -> Path:
        return self.root / f"index-{namespace}.md"

    def labels_index_path(self) -> Path:
        """`index-labels.md` — every page's label, complete."""
        return self.root / "index-labels.md"

    def labels(self) -> dict[str, str]:
        """`{page: label}` — what a surface shows for each page; `{}` when the index is absent."""
        try:
            text = self.labels_index_path().read_text(encoding="utf-8")
        except OSError:
            return {}
        out: dict[str, str] = {}
        for line in text.splitlines():
            if line.startswith("- [[") and "]] — " in line:
                name, _, lab = line[4:].partition("]] — ")
                out[name] = lab
        # a WRITTEN title is authoritative in its own chain (`titles()`) — laid over the derived file so a title
        # set a second ago is the label at once, before the drain rebuilds `index-labels.md`.
        out.update(self.titles())
        return out

    def open_threads_index_path(self) -> Path:
        """`index-open-threads.md` — every UNRESOLVED session-frame, derived once per frame at the rebuild."""
        return self.root / "index-open-threads.md"

    def open_threads(self) -> list[tuple[str, list[str], int, str, str]]:
        """`(name, projects, mtime_ns, problem, why)` per unresolved session-frame — `[]` when the index is
        absent.
        """
        import json as _json
        try:
            text = self.open_threads_index_path().read_text(encoding="utf-8")
        except OSError:
            return []                                       # silent-ok: an absent index is an empty one; `build_index` writes it
        out: list[tuple[str, list[str], int, str, str]] = []
        for line in text.splitlines():
            if not (line.startswith("- [[") and "]] · " in line and " — " in line):
                continue
            name, _, rest = line[4:].partition("]] · ")
            head, _, payload = rest.partition(" — ")
            projects, _, mtime = head.partition(" · ")
            try:
                problem, why = _json.loads(payload)
                out.append((name, [p for p in projects.split(",") if p], int(mtime), str(problem), str(why)))
            except (ValueError, TypeError) as exc:
                from engram import logs as _logs
                _logs.swallowed("store", f"reading the open-thread row of {name}", exc, advisory=True)
        return out

    def kinds(self) -> dict[str, str]:
        """`{page: kind}` for every page, from the META indexes alone. An arc's settled links are chosen by it."""
        out: dict[str, str] = {}
        for ns in NAMESPACES:
            try:
                text = self.meta_index_path_for(ns).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue                                    # silent-ok: a namespace with no pages has no meta index
            for line in text.splitlines():
                if line.startswith("- [[") and "]] · " in line:
                    name, _, rest = line[4:].partition("]] · ")
                    out[name] = rest.split(" · ", 1)[0].strip()
        return out


    def _latest_per_page(self, chain: str, kind: str, accept) -> dict[str, str]:
        """`{page: value}` from a beside-the-page chain — the latest sealed `kind` event per page wins, renames
        followed.
        """
        from engram.chain import Chain
        from engram import rename as _rename
        try:
            events = Chain(self.chain_path(chain)).events()
        except Exception as exc:                    # noqa: BLE001 — a beside-the-page read may never break a rebuild
            from engram import logs as _logs
            _logs.swallowed("store", f"reading the {chain} chain", exc)
            return {}
        mapping = _rename.rename_map(self) if events else {}
        out: dict[str, str] = {}
        for ev in events:
            if ev.kind == kind and ev.page and accept(str(ev.content_hash)):
                out[mapping.get(ev.page, ev.page)] = str(ev.content_hash)
        return out

    def _scope_events(self) -> dict[str, str]:
        """`{page: scope}`."""
        return self._latest_per_page("scope", "scope-set", is_scope)

    def titles(self) -> dict[str, str]:
        """`{page: written title}`; a cleared title (`""`) is absent."""
        return {k: v for k, v in self._latest_per_page("title", "title-set", lambda v: True).items() if v}

    def scopes(self) -> dict[str, str]:
        """`{page: scope}` for every page that applies beyond its projects — read from the SCOPE CHAIN, its
        authoritative record, as `titles()` reads its own: a scope set a second ago applies at once, with no
        derived file between the write and the advisor. Same rule as the scope index: the latest per page,
        `project` clears it, only pages that exist. The scope chain is a few dozen events and renames come
        from the cached map.
        """
        return {n: sc for n, sc in self._scope_events().items()
                if sc != SCOPE_PROJECT and (self.pages_dir / f"{n}.md").exists()}

    def sessions_index_path(self) -> Path:
        """`session → its pages`. A DIFFERENT AXIS from the namespace indexes, hence its own file."""
        return self.root / "index-by-session.md"

    def keyword_index_path_for(self, namespace: str) -> Path:
        return self.root / f"index-{namespace}-keywords.md"

    def meta_index_path_for(self, namespace: str) -> Path:
        """Per-page facts the advisor needs but the row does not carry: `kind`, `status`, `links`."""
        return self.root / f"index-{namespace}-meta.md"

    def keys_index_path_for(self, namespace: str) -> Path:
        """The retrieval-keys index — a THIRD file, not more bytes in the budget-capped tier 1. Growing each
        hot row would evict whole pages from it: the advisor would gain vocabulary and lose corpus.
        """
        return self.root / f"index-{namespace}-keys.md"

    def searched_namespaces(self) -> tuple[str, ...]:
        """The namespaces `ask` reads."""
        return tuple(ns for ns in NAMESPACES if ns not in UNSEARCHED)

    def page_path(self, name: str) -> Path | None:
        """Where a page lives, whatever its namespace — so a `parent:` reference resolves across the boundary.
        References are by NAME, never by path, which is what makes that hold.
        """
        candidate = self.pages_dir / f"{name}.md"
        return candidate if candidate.exists() else None

    def chain_names(self) -> list[str]:
        """Every chain this store HAS — the main log plus each `chains/<name>/` on disk."""
        names = ["log"] if (self.log_path.exists() or self.log_path.with_suffix("").is_dir()) else []
        if self.chains_dir.is_dir():
            names += sorted(d.name for d in self.chains_dir.iterdir() if d.is_dir())
        return names

    def chain_for(self, name: str):
        """The `Chain` for one of `chain_names()` — `log` is the main chain, anything else a sidechain."""
        from engram.chain import Chain
        return Chain(self.log_path if name == "log" else self.chain_path(name))

    def chain_path(self, name: str) -> Path:
        """The path of an ACT-R sidechain (session / proc / epi / idea / mile)."""
        return self.chains_dir / f"{name}.jsonl"

    @staticmethod
    def root_of_chain(chain_path) -> Path:
        """The store a sidechain belongs to: the inverse of `chain_path`, kept beside it so the two cannot
        drift. A reader that is handed a chain and needs a store-wide fact (`projects.merged_into`) asks
        here.
        """
        return Path(chain_path).parent.parent

    def harden(self) -> None:
        """Own the store's on-disk permissions: root + every subdir `0700`, every file `0600` — owner-only.
        This is the ON-BOX half of keeping the store private: on a shared box the store must not be
        world/group readable (it was `0775`/`0664`). Idempotent; the daemon runs it every tick so files
        created under a loose umask converge to tight perms.
        """
        import os
        if os.name == "nt" or not self.root.exists():
            return   # Windows: Unix mode bits do not apply; the store is ACL-scoped under the user profile
        os.chmod(self.root, 0o700)
        for p in self.root.rglob("*"):
            try:
                os.chmod(p, 0o700 if p.is_dir() else 0o600)
            except OSError:
                pass

    def perms_ok(self) -> bool:
        """True iff the store root and every file/dir under it are owner-only — no group/other bits. On
        Windows, Unix mode bits are meaningless (NTFS uses ACLs and the store lives under the per-user
        profile), so the on-box owner-only guarantee holds by construction — return True.
        """
        import os
        import stat
        if os.name == "nt" or not self.root.exists():
            return True
        for p in [self.root, *self.root.rglob("*")]:
            try:
                mode = os.stat(p).st_mode
            except FileNotFoundError:
                continue                    # silent-ok: removed since it was listed — nothing is left for anyone to read
            if stat.S_IMODE(mode) & 0o077:
                return False
        return True

    def _admit(self, path: Path) -> "Page | None":
        """Parse AND classify one page for a walk — `None`, recorded, if it cannot be."""
        try:
            page = parse_page(path)
            namespace_of(page.kind)                  # the classification a walk would have done
            return page
        except Exception as exc:  # silent-ok: RECORDED in `self.unreadable` (name, why) and named by `doctor`; KeyError / decode / OSError
            try:
                size = path.stat().st_size
            except OSError:
                size = -1
            why = ("0 bytes — the truncation a failed write leaves behind" if size == 0
                   else f"{type(exc).__name__}: {str(exc).splitlines()[0][:90]}")
            self.unreadable.append((path.stem, why))
            return None

    def unreadable_pages(self) -> list[tuple[str, str]]:
        """`(name, why)` for every page file this store cannot classify — the sweep `doctor` names."""
        self.unreadable = []
        if self.pages_dir.is_dir():
            for path in sorted(self.pages_dir.glob("*.md")):
                self._admit(path)
        return list(self.unreadable)

    def pages(self, contexts=None) -> list[Page]:
        if not self.pages_dir.is_dir():
            return []
        from engram import rename as _rename
        mapping = _rename.rename_map(self)
        used = self._cite_counts(mapping)
        # admit only what can be classified; the rest is recorded in `self.unreadable`.
        self.unreadable = []
        pages = [pg for pg in (self._admit(p) for p in sorted(self.pages_dir.glob("*.md")))
                 if pg is not None]
        axes = self._derived_axes(pages, mapping)
        ctx = self._contexts_by_engram(contexts, sole=True)        # a page's contexts are its sole-answer asks
        self._walk_used, self._walk_ctx = used, ctx      # what an index ledger keeps beside the pages
        self._walk_axes = None                           # the full walk's axes are read off the pages it returns
        return [replace(p, used=used.get(p.name, 0),
                        verified=axes[p.name][0], source_authority=axes[p.name][1],
                        contexts=ctx.get(p.name, []))
                for p in pages]

    def _contexts_by_engram(self, contexts=None, *, sole: bool = False) -> dict[str, list[str]]:
        """`{engram: [ask, …]}` from the CONTEXT STORE — the one home."""
        out: dict[str, list[str]] = {}
        try:
            from engram import context as _context
            # `contexts` is a rebuild's one walk; read here only when no walk was handed in.
            for c in (_context.all_contexts(self.root) if contexts is None else contexts):
                for i in c.interpretations:
                    # 🔑 an interpretation naming SEVERAL pages records what came back, not what answered:
                    # its words on every one of them cost the live real-question set 83/109 against 89 without asks
                    if sole and len(i.answers) != 1:
                        continue
                    for e in i.answers:
                        out.setdefault(e, []).append(i.ask)
        except Exception as exc:
            from engram import logs as _logs
            _logs.swallowed("store", "reading the context store", exc)
        return out

    def _derived_axes(self, pages: list[Page],
                      mapping: dict[str, str] | None = None) -> dict[str, tuple[str, str]]:
        """The two trust axes LIVE-DERIVED from the `attest` chain — never the frontmatter, which is retired as
        truth. Returns `{name: (verified_state, source_authority)}`.
        """
        from engram.chain import Chain
        from engram import rename as _rename
        try:
            from engram import axes as _axes
            if _axes.is_current(self):
                _map = mapping if mapping is not None else _axes.renames(self.root)
                _by_name = {p.name: p for p in pages}
                return _sidecar_verdicts(_axes.axes_of(self, list(_by_name), _map),
                                         lambda n: page_hash(_by_name[n]))
        except Exception as exc:            # noqa: BLE001
            from engram import logs as _logs
            _logs.swallowed("store", "reading the derived trust axes (falling back to the chain)", exc)

        # ── the FULL derivation — correct, and what every miss above degrades to ───────────────────
        _map = _rename.rename_map(self) if mapping is None else mapping
        events = [replace(e, page=_rename.canonical(e.page, _map))
                  for e in Chain(self.chain_path("attest")).events()]
        refuted = {(e.page, e.content_hash) for e in events if e.kind == "refute"}
        best: dict[tuple[str, str], int] = {}       # (page, content_hash) → top LIVE method weight
        ever: set[str] = set()                      # pages that were EVER really attested (any hash)
        from engram import attest as _attest_k
        _kind_of = _attest_k.kind_reader(self.root)
        for ev in events:
            if ev.kind != "attest":
                continue
            # ONE decoder. This is the TRUST AXIS derivation — the most load-bearing
            # reader of this format in the system — and it was hand-splitting it.
            from engram import attest as _attest
            _a = _attest.decode(ev.content_hash)
            _w = _attest.weight(_a, lambda _p=ev.page: _kind_of(_p))   # the one conversion
            if not _a.page_hash or _w < 2:
                continue
            ever.add(ev.page)                       # a real attestation existed, refuted or not
            if (ev.page, ev.content_hash) not in refuted:
                key = (ev.page, _a.page_hash)
                best[key] = max(best.get(key, 0), _w)
        weight_to_method = {v: k for k, v in ATTEST_METHODS.items()}
        out: dict[str, tuple[str, str]] = {}
        for p in pages:
            w = best.get((p.name, page_hash(p)), 0)
            if w >= 2:
                out[p.name] = ("attested", weight_to_method[w])
            else:
                out[p.name] = ("stale" if p.name in ever else "unattested", "inferred")
        return out

    def authority_for(self, names: "set[str] | frozenset[str]") -> dict[str, str]:
        """`{name: source_authority}` for JUST these pages — the tie-break `ask` needs, without `pages()`."""
        return {n: a for n, (_verified, a) in self.axes_for(names).items()}

    def axes_for(self, names: "set[str] | frozenset[str]") -> dict[str, tuple[str, str]]:
        """`{name: (verified_state, source_authority)}` for JUST these pages — see `authority_for`."""
        paths = {n: self.pages_dir / f"{n}.md" for n in sorted(names)}
        paths = {n: p for n, p in paths.items() if p.exists()}
        # on the sidecar fast path a page is READ only if a verdict can depend on its hash — one with no live
        # attestation is `unattested`/`stale` whatever it holds. One `ask` read 4,223 whole pages here to label 277.
        try:
            from engram import axes as _axes
            if _axes.is_current(self):
                return _sidecar_verdicts(_axes.axes_of(self, list(paths), _axes.renames(self.root)),
                                         lambda n: page_hash(parse_page(paths[n])))
        except Exception as exc:            # noqa: BLE001
            from engram import logs as _logs
            _logs.swallowed("store", "reading the bounded trust axes (falling back to the pages)", exc)
        return self._derived_axes([parse_page(p) for p in paths.values()])

    def status_for(self, names: "set[str] | frozenset[str]") -> dict[str, str]:
        """`{name: lifecycle status}` for JUST these pages."""
        return {n: _schema.lifecycle(v) for n, (v, _authority) in self.axes_for(names).items()}

    def _cite_counts(self, mapping: dict[str, str] | None = None) -> dict[str, int]:
        """The `used` axis, LIVE-DERIVED: the number of DISTINCT QUESTIONS each page has answered — not the
        number of times `ask` was invoked.
        """
        from engram.chain import Chain
        from engram import cites as _cites
        from engram import rename as _rename
        mapping = _rename.rename_map(self) if mapping is None else mapping
        # 🚀 the PARSE is a fold, resumed from `.folds/cite-pairs.json`: the raw `(page, query-half)`
        # pairs, first-seen order. The rename map and the dedup stay HERE, after it, so a rename still corrects every
        # historical cite: only the parse is resumed, never the derivation.
        log = Chain(self.log_path)
        pairs = log.fold(log.fold_checkpoint("cite-pairs"), _CITE_PAIRS_FOLD, dict, _cite_pairs_step)
        seen: set[tuple[str, str]] = set()
        counts: dict[str, int] = {}
        for raw in pairs:
            page, _, q = raw.partition(_cites.SEP)
            key = _rename.canonical(page, mapping)
            if (key, q) in seen:
                continue
            seen.add((key, q))
            counts[key] = counts.get(key, 0) + 1
        return counts

    _INDEX_INPUT_DIRS = ("pages", "context", "chains/attest", "log", "chains/scope", "chains/title")
    _INDEX_INPUT_FILES = ("config.toml", "recall.jsonl")   # `recalls.FILE`, read by `keys.recall_contexts`

    #: Not an input, so it never invalidates itself.
    _INDEX_STAMP = ".index-fingerprint"

    def _input_walk(self) -> dict[str, list[str]]:
        """"""
        out: dict[str, list[str]] = {}
        for name in self._INDEX_INPUT_DIRS:
            base = self.root / name
            if base.is_dir():
                out[name] = _files_under(base, self.root)                   # relative to the store
        for name in self._INDEX_INPUT_FILES:
            f = self.root / name
            try:
                st = f.stat()
                out[name] = [f"{name}\x1e{st.st_mtime_ns}\x1e{st.st_size}"]
            except OSError:
                out[name] = [f"{name}\x1eabsent"]
        return out

    def _index_fingerprint(self, walk: "dict[str, list[str]] | None" = None) -> str:
        """Identity of everything the rebuild reads — `(path, mtime_ns, size)` per file, hashed."""
        walk = self._input_walk() if walk is None else walk
        parts: list[str] = []
        for name in (*self._INDEX_INPUT_DIRS, *self._INDEX_INPUT_FILES):
            parts.extend(walk.get(name, ()))
        # the RULES the index is built by are an input too. Without this an index built under earlier rules
        # was "current" for as long as no file changed, whatever `_LEDGER_VERSION` said.
        parts.append(f"rules:{self._LEDGER_VERSION}")
        return content_hash("\n".join(parts))

    _LEDGER = ".index-ledger"
    _LEDGER_V8 = ".index-ledger.json"
    _LEDGER_SHARDS = 64
    _LEDGER_VERSION = 13                    # 13: a run of encoded data holds no term; 12: a page's contexts are its ONE-answer questions; 11: a row's rendered parts + the df they were ranked under; 10: a command page's signature `g`; 9: sharded; 8: stamps relative to the store; 7: a page's lede for the duplicate check; 6: kept BY INPUT; 5: a frame's open thread; 4: complete summaries; 3: `scope` left the page

    _LEDGER_GROUPS: dict[str, tuple[str, ...]] = {"axes": ("chains/attest", "log"), "used": (), "ctx": ("context",)}
    _LEDGER_WHOLE = ("config.toml",)

    def _ledger_stamps(self, walk: "dict[str, list[str]] | None" = None) -> dict[str, str]:
        """`{group: stamp}` for each `_LEDGER_GROUPS` entry, plus `whole` — taken BEFORE anything is derived,
        so a change landing mid-build leaves a stamp older than the data and the next rebuild re-derives
        (the safe direction). From the build's one `_input_walk` — every group input is an index input.
        """
        walk = self._input_walk() if walk is None else walk
        out: dict[str, str] = {}
        for group, names in self._LEDGER_GROUPS.items():
            out[group] = content_hash("\n".join(p for name in names for p in walk.get(name, ())))
        out["used"] = self._used_inputs_stamp()          # the events it reads, not the log's bytes
        out["whole"] = self._ledger_whole_stamp()
        return out

    def _used_inputs_stamp(self) -> str:
        """The `used` group's stamp: the cite and rename events of `log`, folded from a checkpoint (only the
        bytes appended since are read). Taken before derivation like every stamp, so an event landing
        mid-build leaves the stamp older than the data and the next build re-derives.
        """
        import json as _json
        from engram.chain import Chain
        log = Chain(self.log_path)
        state = log.fold(log.fold_checkpoint("used-inputs"), _USED_INPUTS_FOLD, dict, _used_inputs_step)
        return content_hash("used-inputs:" + _json.dumps(state, sort_keys=True))

    def _ledger_whole_stamp(self) -> str:
        """The stamp of the inputs that void the WHOLE ledger (`config.toml`) — the only one `dedupe_rows`
        needs.
        """
        whole: list[str] = []
        for name in self._LEDGER_WHOLE:
            f = self.root / name
            try:
                st = f.stat()
                whole.append(f"{name}\x1e{st.st_mtime_ns}\x1e{st.st_size}")
            except OSError:
                whole.append(f"{name}\x1eabsent")
        return content_hash("\n".join(whole))

    #: what `authoring.find_duplicate` compares a new page against: `body[:LEDE_CHARS]`, the exact slice it
    #: passes `covers()`. Kept on the ledger row so the check opens no unchanged page.
    LEDE_CHARS = LEDE_CHARS                 # the ONE home is the module constant

    def page_named(self, name: str) -> "Page | None":
        """The page called `name`, reading ONE file when its file is `<name>.md` — else the walk, exactly as
        `next(x for x in self.pages() if x.name == name)` found it. `None` when no page is called that.
        """
        path = self.pages_dir / f"{name}.md"
        if path.is_file():
            pg = self._admit(path)
            if pg is not None and pg.name == name:
                return pg
        return next((x for x in self.pages() if x.name == name), None)

    def dedupe_rows(self) -> "list[tuple[str, str, str, str]]":
        """`(name, kind, summary, lede)` for every page `pages()` would admit, in its order — the duplicate
        check's ONE reader. A page whose `(mtime_ns, size)` matches its ledger row is served from the row
        and its file is never opened; a page that moved, or that the ledger lacks, is admitted and read as
        `pages()` would. With no ledger at all (a fresh store), it IS `pages()`.
        """
        led = self._load_ledger(self._ledger_whole_stamp())
        if led is None:
            return [(pg.name, pg.kind, pg.summary, pg.lede) for pg in self.pages()]
        rows = led.get("pages") or {}
        out: list[tuple[str, str, str, str]] = []
        for fn in sorted(e.name for e in os.scandir(self.pages_dir)
                         if e.name.endswith(".md") and not e.name.startswith(".")):   # `pages()`'s set and order
            path = self.pages_dir / fn
            try:
                st = path.stat()
            except OSError:
                continue                                        # vanished since the listing
            ent = rows.get(fn)
            if ent and ent.get("m") == st.st_mtime_ns and ent.get("s") == st.st_size and ent.get("l") is not None:
                out.append((ent["page"]["name"], ent["page"]["kind"], ent["page"]["summary"], ent["l"]))
                continue
            pg = self._admit(path)
            if pg is not None:
                out.append((pg.name, pg.kind, pg.summary, pg.lede))
        return out

    def dedupe_rows_of(self, files) -> "list[tuple[str, str, str, str, str]]":
        """`(file name, name, kind, summary, lede)` for the named page FILES only, in file order — one read
        each, never the ledger and never a walk (a pending page, or one whose file moved since the duplicate
        index was built, is compared from its file). The values are `_admit`'s — what `dedupe_rows` serves
        for a page it re-reads. A file that is gone, or holds no admissible page, is simply absent.
        """
        out: list[tuple[str, str, str, str, str]] = []
        for fn in sorted(set(files)):
            path = self.pages_dir / fn
            if not path.is_file():
                continue
            pg = self._admit(path)
            if pg is not None:
                out.append((fn, pg.name, pg.kind, pg.summary, pg.lede))
        return out

    def _load_ledger(self, whole: str) -> dict | None:
        """The ledger, when its version and its WHOLE-ledger inputs are unchanged — else `None` (walk
        everything). No other input voids it any more; each is a group `_pages_from_ledger` re-derives on
        its own stamp.
        """
        import json as _json
        base = self.root / self._LEDGER
        try:
            head = _json.loads((base / "head.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(head, dict) or head.get("v") != self._LEDGER_VERSION or head.get("whole") != whole:
            return None
        # what is on disk, file by file — the save compares against it and rewrites only what differs. A
        # missing or unreadable shard or group is simply absent: its pages are re-read, its group re-derived.
        disk: dict[str, object] = {"head.json": head}
        for name in [f"group-{g}.json" for g in self._LEDGER_GROUPS] + ["group-df.json"] + \
                [f"pages-{i:02d}.json" for i in range(self._LEDGER_SHARDS)]:
            try:
                got = _json.loads((base / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):       # silent-ok: an absent part of derived state is re-derived, and rewritten
                continue
            if isinstance(got, dict):
                disk[name] = got
        self._ledger_disk = disk
        rows: dict = {}
        for i in range(self._LEDGER_SHARDS):
            rows.update(disk.get(f"pages-{i:02d}.json") or {})
        return {"v": head["v"], "whole": head["whole"], "pages": rows,
                "groups": {g: disk[f"group-{g}.json"] for g in self._LEDGER_GROUPS if f"group-{g}.json" in disk}}

    def _pages_from_ledger(self, led: dict, stamps: dict[str, str], page_stamps: "dict[str, tuple[int, int]]") -> "tuple[list[Page], dict[str, dict], dict[str, list[set[str]]], dict, list[str]]":
        """`(entries, counts, context_keys, threads, rederived)` as `pages()` + the term sidecars + the context
        walk + each frame's open thread would give them. Re-reads only the page files whose `(mtime_ns,
        size)` moved, and re-derives only the GROUPS whose stamp moved; `rederived` names them. `threads`
        holds `{name: [problem, why] | None}` for every frame the ledger served.
        """
        rows = led.get("pages") or {}
        groups = led.get("groups") or {}
        self.unreadable = []
        entries: list = []
        known: dict[str, dict] = {}
        threads: dict[str, list[str] | None] = {}
        ledes: dict[str, str | None] = {}
        fresh: list[tuple[int, Path]] = []
        file_of: dict[str, str | None] = {}
        self._ledger_file_of = file_of
        # THE DELTA, from what this pass decides anyway: the rows the save must touch are the pages it re-read
        # (`fresh_pages`), the served ones whose counts are computed now (`settle`), and the loaded rows not `kept`.
        kept: set[str] = set()
        settle: set[str] = set()
        fresh_pages: dict[str, "Page"] = {}
        signatures: dict[str, str] = {}                 # `{file name: command signature}`, captured at parse
        from engram import commands as _commands_mod
        self._signatures = signatures
        self._ledger_rows_loaded = rows                         # the save reuses an unchanged page's row as loaded
        # The GROUPS first: `used` and `ctx` need no page, and a held `axes` holds every name but a re-read
        # page's — so a served page is constructed ONCE, with its final fields, instead of built and then `replace`d.
        rederived: list[str] = []

        def _held(group: str):
            g = groups.get(group) or {}
            return g.get("data") if g.get("stamp") == stamps[group] else None

        from engram import rename as _rename
        _mapping = None

        def mapping():
            nonlocal _mapping
            if _mapping is None:
                _mapping = _rename.rename_map(self)
            return _mapping

        used = _held("used")
        if used is None:
            used, _ = self._cite_counts(mapping()), rederived.append("used")
        held_ctx = _held("ctx")
        if held_ctx is None:
            from engram import context as _context
            from engram.keys import context_keys as _context_keys
            try:
                _nodes = _context.all_contexts(self.root)
            except Exception as exc:            # noqa: BLE001 — each reader then walks for itself, as `build_index` does
                from engram import logs as _logs
                _logs.swallowed("store", "walking the context store once for the ledger", exc)
                _nodes = None
            ctx = self._contexts_by_engram(_nodes, sole=True)
            ck = _context_keys(self, contexts=_nodes)
            rederived.append("ctx")
        else:
            ctx = held_ctx.get("ctx") or {}
            ck = {name: [set(k) for k in sets] for name, sets in (held_ctx.get("ck") or {}).items()}
        held_axes = _held("axes")
        final: list[bool] = []                                  # aligned with `entries`: True ⇒ built with final fields
        for fn in sorted(page_stamps):                          # `glob("*.md")`'s set and order
            path = self.pages_dir / fn
            m, s = page_stamps[fn]
            ent = rows.get(fn)
            if ent and ent.get("m") == m and ent.get("s") == s:
                _nm = ent["page"]["name"]
                file_of[_nm] = None if _nm in file_of else fn
                kept.add(fn)
                if ent["page"]["kind"] == "command":
                    signatures[fn] = ent.get("g") or ""     # carried under the file's own stamp
                if ent.get("c") is None and namespace_of(ent["page"]["kind"]) not in UNSEARCHED:
                    settle.add(fn)                  # `_accumulate_doc_freq` computes its counts this build
                # the page FILE decides these; the groups decide the rest — final now when the held axes cover the name
                _ax = held_axes.get(_nm) if held_axes is not None else None
                if _ax is not None:
                    entries.append(Page(path=path, verified=_ax[0], source_authority=_ax[1], used=used.get(_nm, 0),
                                        contexts=ctx.get(_nm, []), **ent["page"]))
                    final.append(True)
                else:
                    entries.append(Page(path=path, verified="", source_authority="", used=0, **ent["page"]))
                    final.append(False)
                ledes[ent["page"]["name"]] = ent.get("l")       # carried, never re-read
                if ent.get("c") is not None:
                    known[ent["page"]["name"]] = ent["c"]
                if ent["page"].get("kind") == "session-frame":
                    threads[ent["page"]["name"]] = ent.get("t")
            else:
                fresh.append((len(entries), path))
                entries.append(None)
                final.append(False)
        for i, path in fresh:
            entries[i] = self._admit(path)
            if entries[i] is not None:
                file_of[entries[i].name] = None if entries[i].name in file_of else path.name
                kept.add(path.name)
                fresh_pages[path.name] = entries[i]
                if entries[i].kind == "command":
                    signatures[path.name] = _commands_mod.page_signature(entries[i])
                ledes[entries[i].name] = entries[i].lede   # of a page this build (re)read: its head
        self._ledes = ledes
        held_axes = _held("axes")
        live = [(pg, fin) for pg, fin in zip(entries, final) if pg is not None]
        pages = [pg for pg, _ in live]
        if held_axes is None:
            axes = self._derived_axes(pages, mapping()) if pages else {}
            rederived.append("axes")
            need_names: set[str] = set()
        else:
            # a moved page's axes bind its NEW content hash, so they are derived for it whatever the chain did
            moved_names = {entries[i].name for i, _p in fresh if entries[i] is not None}
            axes = {name: tuple(v) for name, v in held_axes.items() if name not in moved_names}
            need = [pg for pg in pages if pg.name not in axes]
            need_names = {pg.name for pg in need}
            axes.update(self._derived_axes(need, mapping()) if need else {})
        # the replace path stays the DEFINITION for every page not built final: a re-read page, every page when
        # the axes were re-derived, and a served page whose name a re-read page shares (its axes were derived above)
        out = [pg if fin and pg.name not in need_names else
               replace(pg, used=used.get(pg.name, 0), verified=axes[pg.name][0], source_authority=axes[pg.name][1],
                       contexts=ctx.get(pg.name, [])) for pg, fin in live]
        self._walk_used, self._walk_ctx, self._walk_axes = used, ctx, {pg.name: list(axes[pg.name]) for pg in pages}
        self._ledger_delta = {"kept": kept, "settle": settle, "fresh": fresh_pages,
                              "collided": any(v is None for v in file_of.values()),
                              "held": {g for g in self._LEDGER_GROUPS if g not in rederived}}
        return out, known, ck, threads, sorted(rederived)

    def _page_stamps(self, walk: "dict[str, list[str]] | None" = None) -> dict[str, tuple[int, int]]:
        """`{file name: (mtime_ns, size)}` for the top-level `pages/*.md` — taken at the START of a build, so a
        page row is never stamped after the content it vouches for was parsed. Read off the build's one
        `_input_walk`, not a second listing; a file that vanished mid-walk gets no row, and is parsed next
        time.
        """
        walk = self._input_walk() if walk is None else walk
        out: dict[str, tuple[int, int]] = {}
        for line in walk.get("pages", ()):
            rel, *stat = line.split("\x1e")
            fn = rel[len("pages/"):]
            if len(stat) != 2 or "/" in fn or not fn.endswith(".md") or fn.startswith("."):
                continue
            out[fn] = (int(stat[0]), int(stat[1]))
        return out

    def _save_ledger(self, stamps: dict[str, str], entries, counts: dict, ck: dict, threads: dict,
                     page_stamps: "dict[str, tuple[int, int]] | None" = None) -> None:
        """Record what this rebuild derived: per page what its FILE decides, per group what its INPUT decides,
        each under the stamp it was derived from. A failure costs the NEXT rebuild its speed, never its
        truth.
        """
        import json as _json
        import zlib
        file_of = getattr(self, "_ledger_file_of", None) or {}
        loaded = getattr(self, "_ledger_rows_loaded", None) or {}
        ledes = getattr(self, "_ledes", None) or {}
        disk = getattr(self, "_ledger_disk", None) or {}
        sigs = getattr(self, "_signatures", None) or {}
        cache = getattr(self, "_row_cache", None) or {}
        delta = getattr(self, "_ledger_delta", None)
        held = (delta or {}).get("held") or set()
        shard_of = lambda fn: f"pages-{zlib.crc32(fn.encode('utf-8')) % self._LEDGER_SHARDS:02d}.json"   # noqa: E731
        files: dict[str, object] = {}
        if delta is not None and loaded and disk and not delta["collided"]:
            # 🔑 THE DELTA: only the shards holding a page re-read, settled or gone are touched; every other
            # shard is what is on disk. The full loop below stays the DEFINITION (a full walk, nothing loaded, or a page
            # name two files share), and `test_the_ledger_delta_equals_a_full_save` holds the two equal.
            gone = loaded.keys() - delta["kept"]
            for fn in sorted(set(delta["fresh"]) | delta["settle"] | (cache.keys() & delta["kept"]) | gone):
                shard = files.get(shard_of(fn))
                if shard is None:
                    shard = files[shard_of(fn)] = dict(disk.get(shard_of(fn)) or {})
                if fn in gone:
                    shard.pop(fn, None)
                elif fn in delta["fresh"]:
                    shard[fn] = self._ledger_row(delta["fresh"][fn], page_stamps[fn], counts, threads, ledes,
                                                 sigs.get(fn), cache.get(fn))
                else:                                       # the same row: its counts settled, its parts re-ranked
                    row = dict(loaded[fn])
                    if fn in delta["settle"]:
                        row["c"] = counts.get(row["page"]["name"])
                    row.update(cache.get(fn) or {})
                    shard[fn] = row
        else:
            files.update(self._ledger_rows_full(entries, counts, threads, page_stamps, file_of, ledes, shard_of))
        # a group this build HELD is written as loaded: its data came from that file, under the same stamp
        # (`ctx`'s `ck` re-sorted from its own sets was 13,835 `sorted()` calls a build, for the same lists).
        for g in ("used", "ctx"):
            if g in held and f"group-{g}.json" in disk:
                files[f"group-{g}.json"] = disk[f"group-{g}.json"]
        axes = getattr(self, "_walk_axes", None) or {pg.name: [pg.verified, pg.source_authority] for pg in entries}
        files.setdefault("group-axes.json", {"stamp": stamps["axes"], "data": axes})
        files.setdefault("group-used.json", {"stamp": stamps["used"], "data": getattr(self, "_walk_used", {}) or {}})
        if "group-ctx.json" not in files:
            files["group-ctx.json"] = self._ctx_group(stamps["ctx"], ck)
        # the df the rows were ranked under, written AFTER every row shard: a crash between leaves rows NEWER
        # than it (re-tested and re-ranked to the same answer), never older
        if getattr(self, "_df_record", None) is not None:
            files["group-df.json"] = self._df_record
        files["head.json"] = {"v": self._LEDGER_VERSION, "whole": stamps["whole"]}
        # rows and groups first, the head LAST, so a crash mid-save leaves the head that voids (a config
        # change) or the rows that stamp themselves (anything else). Only what differs from what is on disk is written.
        base = self.root / self._LEDGER
        try:
            base.mkdir(exist_ok=True)
            for name, content in files.items():
                # compared as dicts, never serialised to compare — dumping all 64 shards IS the cost that writing only
                # the changed ones removed. A field read back as a list where it was built as a tuple can only
                # look CHANGED: a write, never a wrong row.
                if name in disk and content == disk[name]:
                    continue
                atomic_write(base / name, _json.dumps(content, sort_keys=True))
                disk[name] = content
            self._ledger_disk = disk
            (self.root / self._LEDGER_V8).unlink(missing_ok=True)
        except (OSError, TypeError, ValueError) as exc:   # silent-ok: derived state — the next build walks instead
            _ = exc

    def _ctx_group(self, stamp: str, ck: dict) -> dict:
        """The ledger's `ctx` group as derived THIS build — each context key set sorted into a list. Built only
        when the group was re-derived; a held one is written as loaded.
        """
        return {"stamp": stamp, "data": {"ctx": getattr(self, "_walk_ctx", {}) or {},
                                         "ck": {name: [sorted(k) for k in sets] for name, sets in ck.items()}}}

    def _row_cache_context(self, df: dict, total: int) -> "dict | None":
        """`{moved, cutoff, ctx_moved, fresh, loaded}` when served rows' cached parts may stand, else `None`
        (no recorded df, or the searched TOTAL moved: every idf shifts by `tf × Δ`, so every row is
        re-ranked).
        """
        disk = getattr(self, "_ledger_disk", None) or {}
        rec = disk.get("group-df.json")
        if not isinstance(rec, dict) or rec.get("total") != total or not isinstance(rec.get("df"), dict):
            return None
        old = rec["df"]
        moved = {t for t in old.keys() | df.keys() if old.get(t) != df.get(t)}
        held = (getattr(self, "_ledger_delta", None) or {}).get("held") or set()
        ctx_moved: set[str] = set()
        if "ctx" not in held:
            was = ((disk.get("group-ctx.json") or {}).get("data") or {}).get("ctx") or {}
            now = getattr(self, "_walk_ctx", None) or {}
            ctx_moved = {n for n in was.keys() | now.keys() if was.get(n) != now.get(n)}
        return {"moved": moved, "cutoff": max(1, int(total * _MAX_DOC_FRACTION)) if total else 1,
                "ctx_moved": ctx_moved, "fresh": set((getattr(self, "_ledger_delta", None) or {}).get("fresh") or ()),
                "loaded": getattr(self, "_ledger_rows_loaded", None) or {}}

    def _row_parts(self, page: "Page", counts: dict, df: dict, total: int, rc: "dict | None", *,
                   searched: bool) -> tuple[list, list]:
        """`(keywords, asks)` for `page`'s tier-2 row. 🔑 A served row's cached parts stand unless they CAN have
        changed — its page was re-read, its contexts moved, or a term whose df moved is in its top 12 or now
        sorts ahead of its 12th under `_row_keywords_ranked`'s own `(-score, term)` key. Anything else is
        re-ranked through the ONE definition. Every SEARCHED row's parts are kept in `self._row_cache` for
        the ledger save — whatever path this build took, so a full walk's ledger equals a delta's; an
        unsearched row's never are.
        """
        fn = (getattr(self, "_ledger_file_of", None) or {}).get(page.name) or page.path.name
        ent = rc["loaded"].get(fn) if rc is not None else None
        if ent is not None and (fn in rc["fresh"] or "k" not in ent or self._kw_can_move(page, counts, ent, df, total, rc)):
            ent_k = None
        else:
            ent_k = ent
        if ent_k is not None:
            keywords, k12 = ent_k["k"], ent_k["k12"]
        else:
            keywords, k12 = _row_keywords_ranked(page, df, total, counts=counts)
        if (ent_k is not None and page.name not in rc["ctx_moved"] and "a" in ent_k
                and not (ent_k["at"] and rc["moved"].intersection(ent_k["at"]))):
            asks, at = ent_k["a"], ent_k["at"]
        else:
            # the page's question vocabulary — terms of the questions ASKED of it, not on the row
            _taken = (_terms(page.summary) | _terms(page.name.replace("-", " "))
                      | _terms(" ".join(page.projects or [])) | set(keywords))
            asks, at = _row_ask_keywords_ranked(page, df, total, _taken)
        if searched:
            part = {"k": keywords, "k12": k12, "a": asks, "at": at}
            if ent is None or fn in rc["fresh"] or any(ent.get(f) != v for f, v in part.items()):   # noqa: SIM102
                self._row_cache[fn] = part
        return keywords, asks

    @staticmethod
    def _kw_can_move(page: "Page", counts: dict, ent: dict, df: dict, total: int, rc: dict) -> bool:
        """True when a term whose df moved can change this row's top 12: it IS in the top 12, or (a candidate
        under the cutoff, not a summary or name term) it now sorts ahead of the 12th — or there is no 12th.
        """
        hit = counts.keys() & rc["moved"]
        if not hit:
            return False
        top = set(ent["k"])
        k12 = ent["k12"]
        skip = _terms(page.summary) | _terms(page.name.replace("-", " "))
        for term in hit:
            if term in skip:
                continue
            if term in top:
                return True
            n = df.get(term, 0)
            if n <= rc["cutoff"] and (k12 is None
                                      or (-(counts[term] * math.log((total + 1) / (n + 1))), term) < (k12[0], k12[1])):
                return True
        return False

    #: the file-decided fields a ledger row carries for its page
    _LEDGER_FIELDS = ("name", "kind", "projects", "verified_claim", "summary", "session", "links", "commits", "content")

    def _ledger_row(self, pg: "Page", stamp: tuple[int, int], counts: dict, threads: dict, ledes: dict,
                    signature: "str | None" = None, parts: "dict | None" = None) -> dict:
        """ONE page's ledger row — the one definition both saves use. 🚨 `stamp` is the one taken BEFORE this
        page was parsed, never a stat now — a save-time stat pairs an edit's NEW stamp with the content
        parsed BEFORE it, and the next build would trust stale content.
        """
        return {"m": stamp[0], "s": stamp[1], "page": {f: getattr(pg, f) for f in self._LEDGER_FIELDS},
                "c": counts.get(pg.name),
                "t": threads.get(pg.name),
                "l": ledes.get(pg.name),                       # the lede captured at parse, never re-read
                "g": signature,                                # a command page's signature, captured at parse
                **(parts or {})}                               # its rendered `kw:`/`asks:` and their 12th key

    def _ledger_rows_full(self, entries, counts: dict, threads: dict, page_stamps, file_of: dict, ledes: dict,
                          shard_of) -> "dict[str, dict]":
        sigs = getattr(self, "_signatures", None) or {}
        cache = getattr(self, "_row_cache", None) or {}
        """`{shard file: {file name: row}}` for EVERY entry — the definition of the ledger's rows, and what the
        delta save must equal. All 64 shards, empty ones included, so a full save leaves none stale. A page
        the start-of-build listing did not see gets no row, and is parsed next time.
        """
        out: dict[str, dict] = {f"pages-{i:02d}.json": {} for i in range(self._LEDGER_SHARDS)}
        for pg in entries:
            if pg.path is None:
                continue
            fn = file_of.get(pg.name) or pg.path.name
            if page_stamps is None or fn not in page_stamps:
                continue
            out[shard_of(fn)][fn] = self._ledger_row(pg, page_stamps[fn], counts, threads, ledes, sigs.get(fn),
                                                     cache.get(fn))
        return out

    def _index_is_current(self, fingerprint: str, *, deep: bool = False) -> int | None:
        """`page count` if the written index already matches `fingerprint`, else `None`."""
        stamp = self.root / self._INDEX_STAMP
        try:
            recorded, count, *flags = stamp.read_text(encoding="utf-8").split("\n")
        except (OSError, ValueError):
            return None
        if recorded != fingerprint:
            return None
        # a DEEP build may early-out only on a DEEP stamp. Saves drain through quick builds within a minute, so
        # the slow lane's deep build found the fingerprint current and skipped the deferred keyword indexes (episodes,
        # secrets) — the live fault `deferred-index-stale`, 2 h behind. A quick build accepts either stamp.
        if deep and "deep" not in flags:
            return None
        if not all(self.index_path_for(ns).exists() for ns in NAMESPACES):
            return None
        if not self.sessions_index_path().exists():
            return None                 # a stamp may not certify an index that is not there
        if not self.open_threads_index_path().exists():
            return None                 # nor a store indexed before the open threads had a file
        try:
            return int(count.strip())
        except ValueError:
            return None

    def index_entries(self, namespaces: tuple[str, ...] | None = None) -> list["Page"]:
        """Lightweight `Page`s read from the INDEX rows — `name`, `kind`, `projects`, `summary`."""
        import re as _re
        out: list[Page] = []
        try:
            on_disk = {e.name for e in os.scandir(self.pages_dir)}
        except OSError:
            on_disk = set()                                 # silent-ok: no pages dir ⇒ no page is on disk, every path None
        row = _re.compile(r"^- \[\[([^\]]+)\]\](?: · ([^—\n]*))?(?: — (.*?))?(?: · kw:.*)?$")
        # 🔗 The META index carries `name · kind · status · links` for EVERY page, so the link graph
        # the linter needs is already a derived view — no page body required. Merged here so one index
        # read serves the relevant list, the arc lookup, the open threads AND the lint counts.
        meta: dict[str, list[str]] = {}
        meta_row = _re.compile(r"^- \[\[([^\]]+)\]\] · ([^·]*) · ([^·]*) · (.*)$")
        for ns in (namespaces or tuple(NAMESPACES)):
            mp = self.meta_index_path_for(ns)
            if not mp.exists():
                continue
            for line in mp.read_text(encoding="utf-8", errors="replace").splitlines():
                m = meta_row.match(line)
                if m:
                    meta[m.group(1)] = [x for x in m.group(4).split(",") if x]
        for ns in (namespaces or tuple(NAMESPACES)):
            text = ""
            for path in (self.keyword_index_path_for(ns), self.index_path_for(ns)):
                if path.exists():
                    text = path.read_text(encoding="utf-8", errors="replace")
                    break
            kind = ""
            for line in text.splitlines():
                if line.startswith("## "):
                    kind = line[3:].strip()
                    continue
                m = row.match(line)
                if not m:
                    continue
                projects = [x.strip() for x in (m.group(2) or "").split(",") if x.strip()]
                out.append(Page(name=m.group(1), kind=kind, projects=projects, verified="",
                                verified_claim="", source_authority="", used=0,
                                summary=(m.group(3) or "").strip(), contexts=[],
                                links=meta.get(m.group(1), []),
                                commits=[], content="",
                                path=(self.pages_dir / f"{m.group(1)}.md") if f"{m.group(1)}.md" in on_disk else None))
        # a page SAVED but not yet derived is read directly, so EVERY index reader (session start, the
        # advisor, recall) sees it: the index lagging a save must never read as "no such page". Same lightweight
        # fields as a row, the evidence axes left empty exactly as above, any stale row replaced.
        from engram import pending as _pending
        _names = _pending.pending_pages(self.root)
        if _names:
            _want = set(namespaces) if namespaces else None
            _fresh = []
            for _n in _names:
                try:
                    _pg = parse_page(self.pages_dir / f"{_n}.md")
                except (OSError, ValueError):
                    continue                                # silent-ok: renamed or removed since it was queued
                if _want is not None and namespace_of(_pg.kind) not in _want:
                    continue
                _fresh.append(Page(name=_pg.name, kind=_pg.kind, projects=list(_pg.projects), verified="",
                                   verified_claim="", source_authority="", used=0, summary=_pg.summary, contexts=[],
                                   links=list(_pg.links), commits=[], content="", path=_pg.path))
            _have = {x.name for x in _fresh}
            out = [x for x in out if x.name not in _have] + _fresh
        return out

    def pages_of_session(self, session_id: str) -> list[tuple[str, str, list[str]]]:
        """`(name, kind, projects)` for every page of the CONVERSATION `session_id` belongs to."""
        import re as _re
        idx = self.sessions_index_path()
        if not session_id or not idx.exists():
            return []
        from engram import session as _session      # local: `session` imports `Store`, so this cannot be top-level
        from engram.chain import Chain as _Chain
        try:
            members = set(_session.chain_of(_Chain(self.chain_path("session")), session_id))
        except Exception as exc:                    # noqa: BLE001 — a handle may never break on a chain read
            from engram import logs as _logs
            _logs.swallowed("store", f"following the conversation of {session_id[:8]}", exc, advisory=True)
            members = {session_id}
        out: list[tuple[str, str, list[str]]] = []
        current = ""
        row = _re.compile(r"^- \[\[([^\]]+)\]\] · ([^·]*) · (.*)$")
        for line in idx.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                current = line[3:].strip()
                continue
            if current not in members:
                continue
            m = row.match(line)
            if m:
                out.append((m.group(1), m.group(2).strip(),
                            [p.strip() for p in m.group(3).split(",") if p.strip()]))
        try:
            cutoff = idx.stat().st_mtime
        except OSError:                     # silent-ok: an unreadable stamp means "trust nothing", handled below
            cutoff = 0.0
        from engram import paths as _paths
        seen = {n for n, _k, _p in out}
        for path in sorted(self.pages_dir.glob("*.md")):
            try:
                if path.stat().st_mtime <= cutoff:
                    continue
            except OSError:
                continue                    # silent-ok: a page that vanished mid-walk is not this reader's finding
            head = _paths.read_head(path)
            fields = {}
            for line in head.splitlines():
                key, _, value = line.partition(":")
                if _ and key.strip() in ("name", "kind", "projects", "session"):
                    fields[key.strip()] = value.strip()
            if fields.get("session", "") not in members:
                continue
            name = fields.get("name") or path.stem
            if name in seen:
                continue
            out.append((name, fields.get("kind", ""),
                        [p.strip() for p in fields.get("projects", "").strip("[]").split(",") if p.strip()]))
        return out

    #: Per-page term counts, kept so a rebuild costs what CHANGED.
    #: DERIVED STATE: safe to delete, and deleting it costs speed, never truth.
    _TERMS_DIR = ".terms"

    _DOCFREQ_STAMP = ".doc-frequencies.json"

    def _accumulate_doc_freq(self, entries, *, deep: bool, scored_ns, known=None,
                             unsearched: "TermTable | None" = None) -> tuple[dict, dict, dict]:
        """`(df, n, counts)` — THE ONE DEFINITION of the corpus's term statistics."""
        df: dict = {True: ({} if unsearched is None else unsearched), False: {}}
        n: dict[bool, int] = {True: 0, False: 0}
        counts: dict[str, dict[str, int]] = {}
        for page in entries:
            un = namespace_of(page.kind) in UNSEARCHED
            n[un] += 1
            if un and not deep:
                continue
            # `known`: a ledger's counts for an unchanged page file; the sidecar read is the same answer.
            c = known[page.name] if known and page.name in known else self._term_counts_for(page)
            if un and unsearched is not None:
                unsearched.add(c)                                  # counted on disk
                continue
            tgt = df[un]
            for term in c:
                tgt[term] = tgt.get(term, 0) + 1
            if not deep and namespace_of(page.kind) in scored_ns:
                counts[page.name] = c
        return df, n, counts

    @staticmethod
    def _doc_freq_record(df: dict, n: dict, *, deep: bool) -> dict:
        """The on-disk shape. `unsearched` is `None` when it was NOT COMPUTED — never `{}`."""
        # The halves themselves, not copies: a copy of the deep pass's unsearched half is millions of
        # entries held twice, and nothing mutates them after this point.
        return {"searched": df[False],
                "unsearched": (df[True] if deep else None),
                "total_searched": n[False],
                "total_unsearched": n[True]}

    def compute_doc_freq(self, *, deep: bool = False) -> dict:
        """The aggregate, computed fresh from the corpus. The reference the persisted copy must match."""
        scored = {ns for ns in NAMESPACES if deep or ns not in UNSEARCHED}
        df, n, _ = self._accumulate_doc_freq(self.pages(), deep=deep, scored_ns=scored)
        return self._doc_freq_record(df, n, deep=deep)

    def _save_doc_freq(self, fingerprint: str, df: dict, n: dict, *, deep: bool) -> None:
        """Persist the aggregate, STAMPED with the fingerprint of the corpus it describes."""
        rec = self._doc_freq_record(df, n, deep=deep)
        rec["fingerprint"] = fingerprint
        try:
            atomic_write_stream(self.root / self._DOCFREQ_STAMP, _sorted_json_chunks(rec))
        except OSError as exc:      # silent-ok: losing derived state loses SPEED, never truth
            _ = exc

    def load_doc_freq(self) -> dict | None:
        """The persisted aggregate if it still describes THIS corpus, else `None`."""
        import json as _json
        try:
            rec = _json.loads((self.root / self._DOCFREQ_STAMP).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if rec.get("fingerprint") != self._index_fingerprint():
            return None
        rec.pop("fingerprint", None)
        return rec


    def _term_counts_for(self, page: "Page") -> dict[str, int]:
        """This page's term counts — from the sidecar when it is still valid, else computed and saved."""
        import json as _json
        if page.path is None:
            return _term_counts(page.body)
        try:
            st = page.path.stat()
            side = self.root / self._TERMS_DIR / f"{page.name}.json"
            raw = _json.loads(side.read_text(encoding="utf-8"))
            if raw.get("m") == st.st_mtime_ns and raw.get("s") == st.st_size and raw.get("w") == WORD_RULE:
                return raw["c"]
        except (OSError, ValueError, KeyError):
            pass                            # silent-ok: any miss recomputes — see the docstring
        try:
            counts = _term_counts_of(page.path)
        except FileNotFoundError as exc:
            # The page was removed after this build listed it: a thread grown under a new name, a merge, a rename.
            # Every other reader of this walk takes a page deleted under it as empty (`Page.raw`); this one opened
            # the file bare, and three slow cycles died here. The next build no longer lists the page.
            from engram import logs as _logs
            _logs.swallowed("store", f"counting the terms of {page.path.name}, removed since this build listed it", exc)
            return {}
        try:
            d = self.root / self._TERMS_DIR
            d.mkdir(parents=True, exist_ok=True)
            st = page.path.stat()
            atomic_write(d / f"{page.name}.json",
                         _json.dumps({"m": st.st_mtime_ns, "s": st.st_size, "w": WORD_RULE, "c": counts},
                                     separators=(",", ":")))
        except OSError as exc:              # an unwritable sidecar costs speed, never correctness
            from engram import logs as _logs
            _logs.swallowed("store", "writing a term sidecar", exc)
        return counts

    def build_index(self, *, deep: bool = False, stats: dict | None = None, step=None) -> int:
        """Write the DERIVED `index.md` router; return the number of pages indexed."""
        import time as _time
        _cpu0 = _time.process_time()
        _opened_before = _PARSE_COUNTS["disk"]
        # the build names its own steps to whoever is timing it (the slow cycle's `lanes.Stages.step`), so
        # the cycle's record says which part of the build took the time and the memory. No caller, no cost.
        _step = step or (lambda _name: None)
        _step("inputs")
        _walk = self._input_walk()                      # the build's ONE walk of its inputs
        fingerprint = self._index_fingerprint(_walk)

        try:
            from engram import axes as _axes
            if not _axes.is_current(self):
                from engram.chain import Chain
                _axes.rebuild(self, Chain(self.chain_path("attest")).events())
        except Exception as exc:            # noqa: BLE001
            from engram import logs as _logs
            _logs.swallowed("store", "rebuilding the derived trust axes", exc)

        cached = self._index_is_current(fingerprint, deep=deep)
        if cached is not None:
            if stats is not None:
                stats.update({"incremental": True, "pages_parsed": 0, "early_out": True})
            return cached

        _stamps = self._ledger_stamps(_walk)            # before anything is derived
        _page_stamps = self._page_stamps(_walk)         # each page's stamp, before it is parsed
        self._ledger_file_of, self._ledger_rows_loaded, self._ledger_delta = {}, {}, None   # per BUILD: never a previous build's
        self._signatures: dict[str, str] = {}
        _led = None if deep else self._load_ledger(_stamps["whole"])
        if stats is not None:
            stats["ledger"] = _led is not None
        _known_threads: dict = {}
        _step("pages")
        if _led is not None:
            entries, _known_counts, _ctx_keys, _known_threads, _rederived = self._pages_from_ledger(_led, _stamps, _page_stamps)
            if stats is not None:
                stats["rederived"] = _rederived
        else:
            try:
                from engram import context as _context_walk
                _ctx_nodes = _context_walk.all_contexts(self.root)
            except Exception as exc:            # noqa: BLE001 — each reader then walks for itself, as before
                from engram import logs as _logs
                _logs.swallowed("store", "walking the context store once for the rebuild", exc)
                _ctx_nodes = None
            entries = self.pages(contexts=_ctx_nodes)
            self._ledes = {pg.name: pg.lede for pg in entries}   # each page's HEAD, never the page whole
            from engram import commands as _commands_sig
            self._signatures = {pg.path.name: _commands_sig.page_signature(pg)   # ONCE per command page
                                for pg in entries if pg.kind == "command" and pg.path is not None}
            from engram.keys import context_keys as _context_keys
            _known_counts, _ctx_keys = {}, _context_keys(self, contexts=_ctx_nodes)
        # each frame's open thread, derived only for a frame this rebuild (re)read; the ledger serves the rest.
        _threads = {pg.name: (_known_threads[pg.name] if pg.name in _known_threads else _open_thread_of(pg))
                    for pg in entries if pg.kind == "session-frame"}
        _scored_ns = {ns for ns in NAMESPACES if deep or ns not in UNSEARCHED}
        _step("term-counts")
        # the unsearched half of the term table lives ON DISK for the build that ranks against it (the deep
        # one), and a page's row is ranked against the counts of its own terms (`_own_counts`). Closed after the rows.
        _table = TermTable(self.root) if deep else None
        _df, _n, _counts = self._accumulate_doc_freq(entries, deep=deep, scored_ns=_scored_ns,
                                                      known=_known_counts, unsearched=_table)
        self._save_doc_freq(fingerprint, _df, _n, deep=deep)
        # the manifest had no product reader once the ledger held each page's
        # (kind, mtime_ns, size); one left by an older build is removed — the ledger is the one home.
        (self.root / ".index-manifest.json").unlink(missing_ok=True)
        _step("rows")
        _opened = _PARSE_COUNTS["disk"] - _opened_before
        if stats is not None:
            # 📏 `pages_parsed` is what this rebuild had to OPEN: the index's cost is counted in pages opened,
            # not wall time. `incremental` says the corpus was not re-read wholesale.
            stats.update({"pages_parsed": _opened, "early_out": False,
                          "incremental": _opened < len(entries)})

        try:
            from engram import telemetry as _telemetry
            _telemetry.record(self, REBUILD_EVENT, {
                "row_ms": round((_time.process_time() - _cpu0) * 1000, 1),
                "rows": len(entries),
                "pages_parsed": _opened,
                "deep": bool(deep),
                "incremental": _opened < len(entries),
            })
        except Exception as exc:   # silent-ok: telemetry never breaks the write path it measures
            _ = exc
        from engram import config as _config
        hot_budget = _config.load(self.root).hot_index_max_bytes
        # tier 2 accumulates the same rows plus body keywords; written alongside, read only on a miss
        # One index per NAMESPACE. Grouped by kind WITHIN a namespace, so a reader still sees
        # the shape of what is there — the grouping was never the problem, the mixing was.
        from engram.keys import keys_index as _ki
        _keys_all = _ki(self, context_part=_ctx_keys)
        if deep:
            from engram import context as _context
            _context.build_index(self.root)
        # the COMMAND TREE is a derived index like every other one here: rebuilt on every
        # write, disposable, and nothing reads it as truth. Building it beside the others is what
        # keeps "when is the index current?" a single answer.
        from engram import commands as _commands
        _commands.build_tree(self, entries, signatures=self._signatures)
        _tree = _commands.read_tree(self.root)
        by_ns: dict[str, list[Page]] = {ns: [] for ns in NAMESPACES}
        _rc = self._row_cache_context(_df[False], _n[False]) if _led is not None and not deep else None
        self._row_cache: dict[str, dict] = {}
        self._df_record = {"total": _n[False], "df": _df[False]}
        _losers: set[str] = set()
        for page in entries:
            if page.kind == "command":
                _key = self._signatures.get(page.path.name) if page.path is not None else None
                if _key is None:
                    _key = _commands.page_signature(page)
                if (_tree.get(_key) or {}).get("engram") not in (None, page.name):
                    _losers.add(page.name)
            by_ns[namespace_of(page.kind)].append(page)

        for namespace, ns_pages in by_ns.items():
            lines = [
                f"# Engram index — {namespace}",
                f"*{len(ns_pages)} pages ({actr_label(namespace)}). Read a row, pick the page, read "
                f"only that page.*",
                "",
            ]
            kw_lines = [
                f"# Engram keyword index — {namespace} (the FALLBACK tier)",
                "*Same rows, plus distinctive body terms. Read only when the lede-only index returns "
                "nothing, so a hit never pays for it.*",
                "",
            ]
            candidates = ns_pages if namespace in UNSEARCHED else \
                [p for p in ns_pages if _schema.is_searchable(p.kind)]
            # a signature loser competes in the FALLBACK tier only (see `_losers` above).
            candidates = [p for p in candidates if p.name not in _losers]
            hot = _within_hot_budget(candidates, hot_budget)
            by_kind: dict[str, list[Page]] = {}
            for page in hot:
                by_kind.setdefault(page.kind or "unsorted", []).append(page)
            kw_by_kind: dict[str, list[Page]] = {}
            for page in ns_pages:      # the FALLBACK tier is never a subset of the hot one
                kw_by_kind.setdefault(page.kind or "unsorted", []).append(page)

            for kind in sorted(by_kind):
                lines.append(f"## {kind}")
                for page in by_kind[kind]:
                    lines.append(_index_row(page))    # tier 1: lede only — the hot path stays cheap
                lines.append("")
            defer_keywords = namespace in UNSEARCHED and not deep
            if not defer_keywords:
                for kind in sorted(kw_by_kind):
                    kw_lines.append(f"## {kind}")
                    for page in kw_by_kind[kind]:
                        _un = namespace in UNSEARCHED
                        _pc = _counts.get(page.name) or self._term_counts_for(page)
                        keywords, asks = self._row_parts(page, _pc, _own_counts(_df[_un], page, _pc) if _un else _df[_un],
                                                         _n[_un], None if _un else _rc, searched=not _un)
                        kw_lines.append(_index_row(page) + (" · kw:" + " ".join(keywords) if keywords else "")
                                        + (" · asks:" + " ".join(asks) if asks else ""))
                    kw_lines.append("")
            # atomic — session-start reads these while the daemon rewrites them.
            atomic_write(self.index_path_for(namespace), "\n".join(lines) + "\n")
            # ⚠️ **DECLINING TO BUILD MAY NEVER CLOBBER WHAT IS ALREADY BUILT.** Writing an empty
            # tier-2 file here would be worse than the cost it saves: `transcript --search` would
            # return a silent miss over a corpus that is actually on disk.
            if not defer_keywords:
                atomic_write(self.keyword_index_path_for(namespace), "\n".join(kw_lines) + "\n")
            from engram.keys import keys_index, render_keys_row
            _all_keys = keys_index(self) if _keys_all is None else _keys_all
            key_lines = [f"# Retrieval keys — {namespace}", ""]
            for page in ns_pages:
                ks = _all_keys.get(page.name)
                if ks:
                    key_lines.append(f"- [[{page.name}]] · " + render_keys_row(ks))
            atomic_write(self.keys_index_path_for(namespace), "\n".join(key_lines) + "\n")
            meta_lines = [f"# Page meta — {namespace}", ""]
            for page in ns_pages:
                meta_lines.append(f"- [[{page.name}]] · {page.kind or ''} · {page.status} · "
                                  + ",".join(page.links))
            atomic_write(self.meta_index_path_for(namespace), "\n".join(meta_lines) + "\n")
        if _table is not None:
            _table.close()                                         # every row is ranked; nothing reads it after
        _step("side-indexes")
        by_session: dict[str, list[Page]] = {}
        for page in entries:
            if page.session:
                by_session.setdefault(page.session, []).append(page)
        sess_lines = ["# Engram index — by session",
                      f"*{sum(len(v) for v in by_session.values())} pages across {len(by_session)} sessions. "
                      f"A session id is a HANDLE: `engram ask --session <id>` follows the continuation chain.*",
                      ""]
        for sid in sorted(by_session):
            sess_lines.append(f"## {sid}")
            for page in sorted(by_session[sid], key=lambda p: p.name):
                sess_lines.append(f"- [[{page.name}]] · {page.kind or ''} · {','.join(page.projects)}")
            sess_lines.append("")
        atomic_write(self.sessions_index_path(), "\n".join(sess_lines) + "\n")
        # scope is read from its OWN chain by `scopes()`; no derived scope file is written any more.
        # every page's LABEL (complete, never cut), one small read for every surface that shows a page.
        from engram import naming as _naming
        label_lines = ["# Page labels — what every surface shows, never cut", ""]
        _titles = self.titles()                                      # a written title is the label
        label_lines += [f"- [[{pg.name}]] — {_titles.get(pg.name) or _naming.label(pg.summary)[0]}"
                        for pg in sorted(entries, key=lambda q: q.name) if pg.summary or pg.name in _titles]
        atomic_write(self.labels_index_path(), "\n".join(label_lines) + "\n")
        # every UNRESOLVED frame, one row each: session start reads this file and opens no frame.
        import json as _json
        thread_lines = ["# Open threads — every unresolved session-frame", ""]
        _file_of = getattr(self, "_ledger_file_of", None) or {}
        for pg in sorted(entries, key=lambda q: q.name):
            t = _threads.get(pg.name)
            if not t or pg.path is None:
                continue
            _st = _page_stamps.get(_file_of.get(pg.name) or pg.path.name)
            if _st is None:
                continue
            mtime_ns = _st[0]
            thread_lines.append(f"- [[{pg.name}]] · {','.join(pg.projects)} · {mtime_ns} — "
                                + _json.dumps(t, ensure_ascii=False))
        atomic_write(self.open_threads_index_path(), "\n".join(thread_lines) + "\n")

        _step("ledger")
        self._save_ledger(_stamps, entries, _counts, _ctx_keys, _threads, _page_stamps)
        _step("dedup")
        # the duplicate check's index moves WITH the pages: the same entries, ledes and start-of-build stamps
        # the ledger rows above are made of (a page the listing did not see gets no entry, and is read next time).
        try:
            from engram import dedup as _dedup
            _dd_ledes = getattr(self, "_ledes", None) or {}
            _dd_cpu0 = _time.process_time()
            _dd = _dedup.sync(self, ((pg.path.name, _page_stamps[pg.path.name], pg, _dd_ledes.get(pg.name))
                                     for pg in entries if pg.path is not None and pg.path.name in _page_stamps))
            _dd["ms"] = round((_time.process_time() - _dd_cpu0) * 1000, 1)     # CPU, never wall (as `row_ms`)
            if stats is not None:
                stats["dedup"] = _dd
            try:
                from engram import telemetry as _telemetry
                _telemetry.record(self, DEDUP_SYNC_EVENT, _dd)
            except Exception as exc:    # silent-ok: telemetry never breaks the write path it measures
                _ = exc
        except Exception as exc:                # noqa: BLE001 — a save then uses the full comparison; the index build stands
            from engram import logs as _logs
            _logs.swallowed("store", "bringing the duplicate check's index up to date", exc, advisory=False)
        try:
            (self.root / self._INDEX_STAMP).write_text(f"{fingerprint}\n{len(entries)}" + ("\ndeep" if deep else ""),
                                                       encoding="utf-8")
        except OSError as exc:                  # an unwritable stamp costs speed, never correctness
            from engram import logs as _logs
            _logs.swallowed("store", "writing the index freshness stamp", exc)
        return len(entries)
