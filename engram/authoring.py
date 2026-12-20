"""Writing a durable page — ONE call, with a duplicate refusal."""
from __future__ import annotations

from engram import naming
from engram.naming import slug

import re
from datetime import date
from pathlib import Path

from engram import projects as _projects

from engram import schema as _schema
from engram.store import Store, namespace_of

DUPLICATE_FLOOR = 0.55

SHORT_DUPLICATE_FLOOR = 0.40

#: How much of the text becomes the slug. Long enough to be readable as a `[[wikilink]]`, short enough
#: that a name is not a sentence ('s malformed-name class).
_SLUG_WORDS = 8


class DuplicatePage(Exception):
    """Raised instead of writing a near-duplicate. Carries the page that already covers it."""

    def __init__(self, existing: str, score: float):
        self.existing, self.score = existing, score
        super().__init__(
            f"a page already covers this: [[{existing}]] (similarity {score:.2f}). Extend it rather "
            f"than adding a second one — duplicating a page is worse than not writing one:\n"
            f"    engram extend {existing} --<slot> \"<what you were about to add>\"\n"
            f"  (`engram extend {existing} --help` lists that page's slots.)")


class PageNotFound(Exception):
    """Raised instead of creating one. `extend` may never write a page that did not exist."""


def extend_page(root: Path, page: str, additions: dict[str, str]) -> Path:
    """Append text to one or more SLOTS of an existing page."""
    store = Store(root)
    hits = sorted(store.pages_dir.glob(f"{page}.md")) or sorted(store.pages_dir.glob(f"*{page}*.md"))
    if not hits:
        raise PageNotFound(f"no page matching {page!r} — `extend` refines an existing page, and will "
                           f"not create one. Check the name with `engram ask`.")
    path = hits[0]

    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---"):
        raise PageNotFound(f"{path.name} has no frontmatter — it is not a typed engram")
    _, fm_block, body = raw.split("---", 2)

    fm: dict[str, str] = {}
    for line in fm_block.strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip()

    kind = fm.get("kind", "")
    spec = _schema.get(kind)                      # raises on an unknown kind, before anything is written
    known = set(spec.slot_names)
    unknown = sorted(set(additions) - known)
    if unknown:
        raise ValueError(f"{path.name} is a {kind!r}; it has no slot(s) {unknown}. "
                         f"Its slots are: {list(spec.slot_names)}")
    if not any((t or "").strip() for t in additions.values()):
        raise ValueError("nothing to add — every slot given was empty, which is a no-op that would "
                         "otherwise report success")

    new_body = body
    for slot, text in additions.items():
        new_body = _schema.append_to_slot(kind, new_body, slot, text)

    # written, SEALED (its content changed), its index row owed — recall reads it until the drain.
    # the write and the seal are ONE call, the door every page writer goes through.
    from engram import pending as _pending
    _pending.write_page(path, f"---{fm_block}---{new_body}")
    _pending.owe_index(root, path.stem)
    return path

def set_title(root: Path, page: str, title: str) -> Path:
    """Write a page's title — what every surface shows for it, beside the page (its file never changes)."""
    from engram import naming
    from engram.chain import Chain
    if title != "":
        if not title.strip():
            raise ValueError("a title of only whitespace — pass \"\" to clear the title instead")
        if "\n" in title or "\r" in title:
            raise ValueError("a title is one line")
        title = " ".join(title.split())
        if len(title) > naming.LABEL_MAX:
            raise ValueError(f"a title is at most {naming.LABEL_MAX} characters ({len(title)} given) — write a shorter "
                             f"one; a title is never cut")
    st = Store(root)
    path = st.pages_dir / f"{page}.md"
    if not path.exists():
        raise PageNotFound(f"no page named {page!r} — `title` takes the exact page name")
    Chain(st.chain_path("title")).append("title-set", page, title)
    from engram import pending as _pending   # sealed on its own chain above; the index row is owed
    _pending.owe_index(root, page)
    return path


def set_scope(root: Path, page: str, scope: str) -> Path:
    """Record where a page applies beyond its `projects` — (amended), the ONE writer of a page's scope."""
    from engram import store as _store
    from engram.chain import Chain
    if not _store.is_scope(scope):
        raise ValueError(f"{scope!r} is not a scope — use `project`, `box` or `host:<name>`")
    st = Store(root)
    path = st.pages_dir / f"{page}.md"
    if not path.exists():
        raise PageNotFound(f"no page named {page!r} — `scope` takes the exact page name")
    Chain(st.chain_path("scope")).append("scope-set", page, scope)
    from engram import pending as _pending   # sealed on its own chain above; the index row is owed
    _pending.owe_index(root, page)
    return path


def _jaccard(a: str, b: str) -> float:
    """Symmetric overlap — `|A ∩ B| / |A ∪ B|`, used for SHORT texts (see `find_duplicate`)."""
    from engram.advise.core import _distinctive

    ta, tb = _distinctive(a), _distinctive(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _similarity(a: str, b: str) -> float:
    """CONTAINMENT, not Jaccard: how much of the SHORTER text the other one already covers."""
    from engram.advise.core import _distinctive

    ta, tb = _distinctive(a), _distinctive(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def covers(text: str, summary: str, body: str = "") -> tuple[float, float]:
    """`(score, floor)` for the ONE question *"does this page already say `text`?"* — `score >= floor` is
    yes.
    """
    MIN_DISTINCTIVE = 6

    from engram.advise.core import _distinctive

    if len(_distinctive(text)) < MIN_DISTINCTIVE:
        return _jaccard(text, summary), SHORT_DUPLICATE_FLOOR
    return _similarity(text, (summary + " " + body).strip()), DUPLICATE_FLOOR


def find_duplicate(store: Store, text: str, kind: str) -> tuple[str, float] | None:
    """The page that already covers `text`, if any — compared within its own namespace."""
    #: Below this many distinctive tokens, CONTAINMENT is noise — but a restatement is still a
    from engram import schema as _schema
    derived = set(_schema.derived_views())

    namespace = namespace_of(kind)
    best: tuple[str, float] | None = None
    for name, page_kind, summary, lede in store.dedupe_rows():
        if page_kind in derived:
            continue
        if namespace_of(page_kind) != namespace:
            continue
        score, floor = covers(text, summary, lede)
        if score >= floor and (best is None or score > best[1]):
            best = (name, score)
    return best


class MissingSlots(ValueError):
    """Required judgement slots were absent. Carries the slot names so the caller can say WHICH."""

    def __init__(self, kind: str, slots: tuple[str, ...]):
        self.kind, self.slots = kind, slots
        super().__init__(f"{kind} needs: {', '.join(slots)}")


def _scrub_context(context: str) -> str:
    """The causing text, made safe and single-line."""
    if not (context or "").strip():
        return ""
    try:
        from engram import secrets as _secrets
        context, _findings = _secrets.redact(context)   # returns (text, findings) — NOT a string
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("authoring", "scrub context", exc, advisory=True)
        return ""                                       # cannot scrub ⇒ store NOTHING, never raw
    return " ".join(context.split())[:400]


def _refuse_if_lossy(kind: str, values: dict, rendered: str) -> None:
    """REFUSE a page whose slots this store could not read back."""
    body = rendered.partition("\n---\n")[2] or rendered
    if not _schema.get(kind).slots:
        return
    read_back = _schema.parse_slots(kind, body)
    for name, value in (values or {}).items():
        wanted = str(value or "").strip()
        if not wanted or name not in read_back:
            continue
        got = (read_back.get(name) or "").strip()
        if got == wanted:
            continue
        lost = wanted[len(got):].strip() if wanted.startswith(got) else wanted
        raise ValueError(
            f"`{kind}` slot `{name}` cannot be READ BACK from the page it would be written to — "
            f"{len(wanted):,} characters in, {len(got):,} out. A slot's value is read only as far "
            f"as the first BLANK line, so everything after it is unreachable even though it lands "
            f"on disk.\n"
            f"  WOULD BE LOST: {lost[:160]!r}\n"
            # the SAME sentence the author was shown before composing — `schema.SLOT_READ_BOUNDARY`,
            # never a second hand-typed wording that the next parser change leaves lying.
            f"  {_schema.SLOT_READ_BOUNDARY} Refusing rather than storing a prefix and reporting "
            f"success.")


def save_typed(root: Path, kind: str, values: dict, project: str | None = None,
               links: list[str] | None = None, force: bool = False,
               context: str = "", context_src: str = "",
               extra: dict | None = None, name: str | None = None,
               session: str | None = None, *, writer: str, receipt: "dict | None" = None) -> Path:
    """Write a typed engram from its judgement slots. Everything else is machine-filled."""
    from datetime import date

    from engram import schema

    spec = schema.get(kind)
    if not spec.authorable:
        raise ValueError(
            f"{kind!r} is DERIVED and may not be hand-authored. The daemon "
            f"rebuilds it, so anything written by hand would be silently overwritten.")
    missing = schema.missing_slots(kind, values)
    if missing:
        raise MissingSlots(kind, missing)

    if kind == "secret":
        from engram import secrets_at_rest
        values = dict(values)
        values["value"] = secrets_at_rest.seal(values.get("value", ""))

    store = Store(root)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    lede = str(values[spec.key_slot]).strip()          # the recall key IS the first slot

    if name:
        path = store.pages_dir / f"{name}.md"
    else:
        if not force:
            duplicate = find_duplicate(store, lede, kind)
            if duplicate:
                raise DuplicatePage(*duplicate)
        name = naming.page_name(lede, max_words=_SLUG_WORDS, fallback=kind)
        path = store.pages_dir / f"{name}.md"
        n = 2
        while path.exists():                           # never silently overwrite
            path = store.pages_dir / f"{name}-{n}.md"
            n += 1
    # the contract, at the write point. `summary` is the first slot's text, which is what
    # `schema.render` puts in the body lede and therefore what selection scores against.
    schema.validate(kind, name=path.stem, summary=str(values.get(spec.slots[0].name, "")),
                    projects=[project or _projects.resolve_here(root)], values=values)
    _extra = dict(extra or {})
    try:
        from engram import session as _session
        _sid = session if session is not None else _session.current(root)
        if _sid:
            _extra.setdefault("session", _sid)
    except Exception as _exc:      # noqa: BLE001 — a label may never destroy the page it labels
        from engram import logs as _logs
        _logs.swallowed("authoring", "resolving the session that wrote this page", _exc)
    if getattr(spec, "requires_session", False) and not str(_extra.get("session", "")).strip():
        from engram import schema as _schema_mp
        raise _schema_mp.MalformedPage(
            f"refusing to write a {kind!r} with no session: this kind records WHICH SESSION it "
            f"belongs to, and without it the arc cannot link it and nothing can attribute it "
            f".\n    Open a session first (`engram session-open`), or pass the session you "
            f"already hold: `save_typed(..., session=<id>)`.")
    _declared: list[str] = []
    for _slot in spec.slots:
        if not getattr(_slot, "links_to", ""):
            continue
        for _ref in str(values.get(_slot.name, "")).split(","):
            _ref = _ref.strip().strip("[]").strip()
            if _ref:
                _declared.append(_ref)
    if _declared:
        # MERGE, never replace: `arc.write` passes derived links of its own, and dropping them here
        # would make this fold a silent regression of.
        _seen = list(links or [])
        links = _seen + [r for r in _declared if r not in _seen]
    # WHO wrote this, declared by the caller and stamped as derived frontmatter. The
    # door serves a person and four producers alike, so only the caller knows; no default.
    if writer not in schema.WRITERS:
        raise ValueError(f"writer must be one of {schema.WRITERS}, got {writer!r}")
    _extra = dict(_extra or {}); _extra["writer"] = writer
    _rendered = schema.render(kind, values, name=path.stem,
                              projects=[project or _projects.resolve_here(root)],
                              created=date.today().isoformat(), links=links, extra=_extra)
    _refuse_if_lossy(kind, values, _rendered)
    # 1 — SAVED = WRITTEN + SEALED, before anything else and before the reply (one door).
    from engram import pending as _pending
    _seq = _pending.write_page(path, _rendered)
    # 3 — everything DERIVED is owed, never waited on: the index row, the arc's links (and with them the
    # superarc), the context phrases. `pending.drain` does them in a batch; recall reads this page meanwhile.
    from engram import arc as _arc_mod
    _ops, _owed = ["index"], {}
    _sess = str(_extra.get("session", "")).strip()
    if kind in _arc_mod.LINKED_KINDS and _sess:
        _ops.append("links")
        _owed.update(session=_sess, project=project or _projects.resolve_here(root))
    _ctx: list[dict] = []
    if (_ctx_text := _scrub_context(context)):
        _ctx.append({"text": _ctx_text, "src": context_src or None})
    slot = _schema.get(kind).context_slot
    if slot and (raw := str(values.get(slot) or "").strip()):
        from engram import keys as _keys
        _ctx += [{"text": c, "src": None}
                 for c in (_scrub_context(x.strip()) for x in raw.split(_keys.PHRASE_SEP.strip()) if x.strip()) if c]
    if _ctx:
        _owed["context"] = _ctx
    _pending.enqueue(root, path.stem, _ops, **_owed)
    _pending.kick(root)
    if receipt is not None:
        receipt.update(seq=_seq, queued=_ops + (["context"] if _ctx else []))
    return path
