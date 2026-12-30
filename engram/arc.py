"""THE ARC WRITER — the derived half of `arc`."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from engram import logs as _logs

#: Trace events that count as an INSTRUCTION (a human turn) and as a COMMAND (work actually run).
#: Declared rather than pattern-matched inline so `shape` cannot quietly start meaning something else.
_INSTRUCTION_EVENTS = ("UserPromptSubmit",)
_COMMAND_EVENTS = ("PostToolUse[Bash]",)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> datetime | None:
    """Tolerant ISO parse — the chain writes several shapes and a crash here would lose the arc."""
    if not value:
        return None
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    # a zone-less stamp is LOCAL time: the session close and the chain write `datetime.now().isoformat()`.
    # Read as UTC it was right only on a UTC box.
    return parsed if parsed.tzinfo else parsed.astimezone()


def ended_key(value: str) -> str:
    """The ONE form of an arc's `ended`: UTC, microseconds, `Z` — fixed width, so a string sort IS a time
    sort. `ended` arrived as UTC seconds with `Z` (`_now_iso`) and as a zone-less local stamp with
    microseconds (the session close), and `superarc` sorted the two as strings. `""` for nothing; an
    unparseable value passes through.
    """
    parsed = _parse_iso(value)
    if parsed is None:
        return str(value or "").strip()
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def elapsed_phrase(ended: str, now: str | None = None) -> str:
    """*"6 minutes ago"* — how long since the previous session closed."""
    then, ref = _parse_iso(ended), _parse_iso(now or _now_iso())
    if then is None or ref is None:
        return "at an unknown time"
    seconds = max(0, int((ref - then).total_seconds()))
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def _session_record(root: Path, session_id: str):
    """The sealed `Session` for this id. Raises rather than returning a blank one."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import session as _session
    for record in _session.sessions_from(Chain(Store(root).chain_path("session"))):
        if record.id == session_id:
            return record
    raise KeyError(
        f"no sealed session {session_id!r} in this store. An arc must not be derived from an unknown "
        f"session — every derived field would be zero and would read as a quiet session.")


def _event_needle(name: str) -> bytes:
    return b'"event": "' + name.encode("utf-8") + b'"'


def _shape(session_id: str) -> dict:
    """instructions · commands · events — the size of the session, free from the trace."""
    from engram import trace
    if not (session_id or "").strip():
        return {"instructions": 0, "commands": 0, "events": 0}
    path = trace.path_for(session_id)
    if not path.exists():
        return {"instructions": 0, "commands": 0, "events": 0}
    instructions = commands = events = 0
    wanted_i = [_event_needle(n) for n in _INSTRUCTION_EVENTS]
    wanted_c = [_event_needle(n) for n in _COMMAND_EVENTS]
    try:
        with path.open("rb") as fh:
            for raw in fh:
                line = raw.strip()
                # The parser keeps a line only if it decodes AND is a dict. `{`…`}` plus the `"event":`
                # key the writer always emits is that same set, without the decode: a torn tail loses
                # its closing brace, and a non-object (`"not a dict"`) never had one.
                if not line.startswith(b"{") or not line.endswith(b"}") or b'"event":' not in line:
                    continue
                events += 1
                if any(n in line for n in wanted_i):
                    instructions += 1
                elif any(n in line for n in wanted_c):
                    commands += 1
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "counting the session trace", exc)
        return {"instructions": 0, "commands": 0, "events": 0}
    return {"instructions": instructions, "commands": commands, "events": events}


def _touched(root: Path, session_id: str, limit: int = 12) -> list[str]:
    """Files THIS session claimed, ranked by claim count — from the sealed work chain."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import work as _work
    counts: Counter = Counter()
    for claim in _work.claims_of(Chain(Store(root).chain_path("work")), session_id):
        counts[claim.subsystem] += 1
    return [page for page, _n in counts.most_common(limit)]


COMPLETED_CAP = 4


def _completions(root: Path, session_id: str, limit: int = COMPLETED_CAP) -> list[str]:
    """`"<subsystem> — <note>"` for this session's most recent completions, NEWEST FIRST."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import work as _work
    done = _work.done_of(Chain(Store(root).chain_path("work")), session_id)
    return [f"{d.subsystem} — {d.note}" if d.note else d.subsystem
            for d in sorted(done, key=lambda d: d.seq, reverse=True)[:limit]]


def _open_anchors(root: Path, project: str, limit: int = 8) -> list[str]:
    """Unresolved frame anchors — what this project still owes, NEWEST first, from the rebuild's
    open-thread index.
    """
    try:
        from engram.store import Store
        rows = sorted((r for r in Store(root).open_threads() if project in r[1]), key=lambda r: (r[2], r[0]))
        return [name for name, *_ in rows[::-1][:limit]]
    except Exception as exc:                      # noqa: BLE001
        _logs.swallowed("arc", "deriving open anchors", exc, advisory=True)
        return []


#: How far BEFORE the session's sealed start a page may still be one of its own. A page is stamped by
#: the filesystem and the session by the chain, and the two clocks are not the same instrument; a
#: minute costs a handful of extra `stat` hits and removes any argument about granularity or skew.
_MTIME_SLACK_S = 60.0


def _frontmatter_of(path: Path) -> str:
    """The frontmatter block, read WITHOUT materialising the body. `""` when there is none."""
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            if not fh.readline().startswith("---"):
                return ""
            lines: list[str] = []
            for line in fh:
                if line.rstrip("\n") == "---":
                    break
                lines.append(line)
            return "".join(lines)
    except OSError as exc:
        _logs.swallowed("arc", f"reading the frontmatter of {path.name}", exc, advisory=True)
        return ""


def _session_floor(root: Path, session_id: str) -> float:
    """The earliest mtime a page of `session_id` can have, or `0.0` for *"cannot say — scan all"*."""
    from engram import session as _session_mod
    started = _parse_iso(_session_mod.start_of(root, session_id) or "")
    return (started.timestamp() - _MTIME_SLACK_S) if started is not None else 0.0


def _pages_of_session(root: Path, session_id: str) -> list:
    """Every page whose frontmatter names `session_id` as the session that WROTE it."""
    out: list[tuple[str, str, list]] = []
    if not session_id:
        return out
    from engram.store import Store as _Store
    indexed = _Store(root).pages_of_session(session_id)
    if indexed:
        return indexed
    # Fall through to the scan when the index has not been built yet (a fresh store, or a rebuild still owed):
    # an empty answer here would silently tell a session it wrote nothing.
    floor = _session_floor(root, session_id)
    try:
        for path in sorted((Path(root) / "pages").glob("*.md")):
            # A page this session WROTE cannot predate the session, and mtime only moves forward, so
            # this can never wrongly exclude one. `stat` beats `open`: 1,457 stats ≈ 16 ms.
            if floor and path.stat().st_mtime < floor:
                continue
            head = _frontmatter_of(path)
            if f"session: {session_id}" not in head:
                continue
            kind = ""
            projects: list = []
            for line in head.split("\n"):
                if line.startswith("kind:"):
                    kind = line.split(":", 1)[1].strip()
                elif line.startswith("projects:"):
                    projects = [x.strip() for x in
                                line.split(":", 1)[1].strip().strip("[]").split(",") if x.strip()]
            out.append((path.stem, kind, projects))
    except Exception as exc:                      # noqa: BLE001 — a derived field, never the page
        _logs.swallowed("arc", "reading this session's pages", exc, advisory=True)
    return out


def _decisions(root: Path, session_id: str, project: str, pages: list | None = None) -> list[str]:
    """The `decision` engrams THIS session took. Derived; never authored."""
    return _settled(root, session_id, project, pages)


LINKED_KINDS: tuple[str, ...] = ("decision", "deferred")


def _settled(root: Path, session_id: str, project: str, pages: list | None = None) -> list[str]:
    """The `decision` and `deferred` pages THIS session wrote — ONE scan for both kinds."""
    rows = _pages_of_session(root, session_id) if pages is None else pages
    return sorted(name for name, kind, projects in rows
                  if kind in LINKED_KINDS and project in (projects or []))


SETTLED_SHOWN = 10


def settled_view(store, links: list[str]) -> tuple[list[tuple[str, str, str]], int]:
    """An arc's settled links — `(name, kind, label)` for the newest `SETTLED_SHOWN`, and how many more
    there are.
    """
    kinds = store.kinds()
    settled = [n for n in links if kinds.get(n) in LINKED_KINDS]

    def _mtime(name: str) -> float:
        try:
            return store.page_path(name).stat().st_mtime
        except OSError:
            return 0.0                                      # silent-ok: an indexed page moved since the rebuild sorts last
    shown = sorted(settled, key=_mtime, reverse=True)[:SETTLED_SHOWN]
    labels = store.labels()
    return [(n, kinds[n], labels.get(n, "")) for n in shown], len(settled) - len(shown)


def _merge_links(path: Path, names: list[str]) -> "Path | None":
    """Fold `names` into an arc's `links:`, MERGING never replacing. `None` when nothing changed."""
    if not names:
        return None
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition("\n---\n")
    if not sep:
        return None
    existing = re.search(r"^links:\s*\[(.*?)\]\s*$", head, re.M)
    have = [x.strip() for x in (existing.group(1) if existing else "").split(",") if x.strip()]
    merged = have + [n for n in names if n not in have]
    if merged == have:
        return None                                    # already current — do not rewrite the file
    line = "links: [" + ", ".join(merged) + "]"
    head = (re.sub(r"^links:\s*\[.*?\]\s*$", lambda _m: line, head, count=1, flags=re.M)
            if existing else head.rstrip("\n") + "\n" + line)
    from engram.paths import atomic_write
    atomic_write(path, head + sep + body)
    return path


#: Produced by the WORK LANE after a session ends, so they can never exist for the arc just written.
#: `backfill_derived_links` adds them to the arcs that came before.
DERIVED_KINDS: tuple[str, ...] = ("frame", "thread")


def backfill_derived_links(root: Path, project: str) -> list[Path]:
    """Give every arc OLDER than the newest a link to the frames/threads it produced."""
    from engram import ids as _ids
    pages = Path(root) / "pages"
    if not pages.exists() or not project:
        return []
    slugs = slugs_of(root, project)      # with the names merged into it

    def _stamp_of(path: Path) -> str:
        return (_ids.parse(path.stem) or {}).get("at", "") or path.stem

    arcs = sorted((p for slug in slugs for p in pages.glob(f"arc-{slug}-*.md")), key=_stamp_of)
    if len(arcs) < 2:
        return []                        # only the newest exists, and the newest is never backfilled

    # ONE pass over the derived pages, grouped by the session that produced them.
    by_session: dict[str, list[str]] = {}
    for kind in DERIVED_KINDS:
        for slug in slugs:
            for page in pages.glob(f"{kind}-{slug}-*.md"):
                parsed = _ids.parse(page.stem)
                if not parsed or parsed["project"] != slug:
                    continue             # legacy prose name, or another project sharing a prefix
                by_session.setdefault(parsed["session"], []).append(page.stem)

    touched: list[Path] = []
    for path in arcs[:-1]:               # every arc EXCEPT the newest
        parsed = _ids.parse(path.stem)
        if not parsed:
            continue
        names = sorted(by_session.get(parsed["session"], []))
        if _merge_links(path, names) is not None:
            touched.append(path)
    return touched


def refresh_links(root: Path, session_id: str, project: str) -> "Path | None":
    """Re-materialise an arc's stored links after a `decision`/`deferred` is written LATER."""
    short = (session_id or "")[:8]
    if not short or not project:
        return None
    pages = Path(root) / "pages"
    matches = [p for slug in slugs_of(root, project) for p in sorted(pages.glob(f"arc-{slug}-*-{short}.md"))]
    if not matches:
        return None
    path = matches[-1]
    settled = _settled(root, session_id, project)
    if not settled:
        return None
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition("\n---\n")
    if not sep:
        return None
    if _merge_links(path, settled) is None:
        return None
    # a derived view is not optional. Nothing else rebuilds the superarc: only `write()`
    # and `cmd_arc` do, and the daemon never does, so a refresh that skipped this would leave the
    # page a session actually READS stale.
    from engram import superarc as _superarc
    _superarc.build(root, project)
    return path


def _produced(root: Path, record, session_id: str = "", pages: list | None = None) -> dict:
    """What this session WROTE — exact now that pages carry their session."""
    from engram.chain import Chain
    from engram.store import Store
    start, end = _parse_iso(record.start), _parse_iso(record.end or _now_iso())
    seen: set[str] = set()
    if start is not None and end is not None:
        try:
            for event in Chain(Store(root).log_path).events():
                stamp = _parse_iso(getattr(event, "ts", "") or "")
                if stamp is not None and start <= stamp <= end and event.page:
                    seen.add(event.page)
        except Exception as exc:                  # noqa: BLE001
            _logs.swallowed("arc", "deriving produced pages", exc, advisory=True)
    if session_id:
        rows = _pages_of_session(root, session_id) if pages is None else pages
        seen.update(name for name, _k, _p in rows)
        return {"at_least": len(seen), "incomplete": False, "blind_to": ""}
    return {"at_least": len(seen), "incomplete": True,
            "blind_to": "a direct `save` seals no event, so hand-authored pages are not counted"}


def project_slug(project: str) -> str:
    """The project as it appears INSIDE an arc id — one home, so construction and matching agree."""
    from engram import naming
    from engram.projects import UNASSIGNED     # a session's project is sealed, at worst `unassigned` — never "unknown"
    return naming.page_name(project or UNASSIGNED, max_words=4, fallback=UNASSIGNED)


def slugs_of(root: Path, project: str) -> list[str]:
    """The project's slug, then the slug of every name merged into it. A page's NAME carries the name its
    session had and is never renamed, so a lookup by name reads every name the project has had.
    """
    from engram import projects as _projects
    return list(dict.fromkeys(project_slug(name) for name in _projects.names_of(Path(root), project)))


def page_id(project: str, started: str, session_id: str) -> str:
    """The arc's NAME, which is its id — `arc-<project>-<YYYYMMDD-HHMMSS>-<session8>`."""
    _proj = project_slug(project)
    _stamp = (started or "").replace("-", "").replace(":", "")
    _stamp = _stamp.split("+")[0].rstrip("Z").replace("T", "-")[:15] or "00000000-000000"
    return f"arc-{_proj}-{_stamp}-{(session_id or 'unknown')[:8]}"


def parse_id(name: str) -> dict | None:
    """`arc-<project>-<YYYYMMDD-HHMMSS>-<session8>` → its parts, or `None` if it is not an arc id."""
    parts = (name or "").split("-")
    if len(parts) < 5 or parts[0] != "arc":
        return None
    project, date, time, sess = "-".join(parts[1:-3]), parts[-3], parts[-2], parts[-1]
    if not (project and date.isdigit() and len(date) == 8 and time.isdigit() and len(time) == 6):
        return None
    return {"project": project, "date": date, "time": time, "session": sess,
            "at": f"{date[:4]}-{date[4:6]}-{date[6:]}T{time[:2]}:{time[2:4]}:{time[4:]}Z"}


UNAUTHORED = "— not authored —"

_PENDING_PRIORITY = "unjudged"


def is_unauthored(text: str) -> bool:
    """Is this `did`/`next` the declared absence rather than something a session wrote?"""
    return UNAUTHORED in (text or "")


def owes_an_arc(root: Path, session_id: str) -> str:
    """Why this session owes an arc, or `""` when it does not. The gate's whole admission rule."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import work as _work
    chain = Chain(Store(root).chain_path("work"))
    changed = []
    for claim in _work.claims_of(chain, session_id):
        if _work.has_declared_intent(claim.claim):
            return f"claimed {claim.subsystem} — {claim.claim}"
        if _work.records_a_modification(claim.claim):
            changed.append(claim.subsystem)
    if changed:
        shown = ", ".join(sorted(set(changed))[:3])
        return f"modified {len(set(changed))} file(s): {shown}"
    written = _pages_of_session(root, session_id)
    if written:
        return f"wrote {len(written)} page(s): {', '.join(sorted(n for n, _k, _p in written)[:3])}"
    sealed = [d for d in _work.done_of(chain, session_id) if d.source != _work.SOURCE_AUTHORED]
    commits = [d for d in sealed if d.source == _work.SOURCE_COMMIT]
    if commits:
        return f"committed {len(commits)} time(s): {'; '.join(d.note for d in commits[-3:])}"
    if sealed:
        return f"declared {len(sealed)} completion(s): {', '.join(d.subsystem for d in sealed[-3:])}"
    return ""


def _predecessor_arc(root: Path, project: str, session_id: str) -> "Path | None":
    """The arc page of the session this one continues, or `None`."""
    from engram import session as _session
    from engram.chain import Chain
    from engram.store import Store
    pred = _session.predecessor_of(Chain(Store(root).chain_path("session")), session_id)
    return page_of(root, project, pred) if pred else None


def page_of(root: Path, project: str, session_id: str) -> "Path | None":
    """THIS session's arc page, found by GLOB on its name — zero page opens."""
    matches = [p for slug in slugs_of(root, project)
               for p in sorted((Path(root) / "pages").glob(f"arc-{slug}-*-{session_id[:8]}.md"))]
    return matches[0] if matches else None


#: Frontmatter key: the work-chain `seq` of the newest completion this arc has already ASKED about.
#: Stamped when the nudge is EMITTED, never when it is answered — ignoring a nudge must not earn a
#: second one on the next turn, which is the difference between a boundary and a nag.
NUDGED_AFTER = "nudged_after"

#: the one line the Stop gate adds at a DERIVED completion (a commit, an authored page): the reason
#: and the dead ends are not on the chain, and this is the moment the session still holds them. Answered, it is a
#: MARK — `frames.markers` reads it from the tool turn and the frame is built from it.
MARK_ASK = ("\U0001f9e9 seal what closed as a frame: engram_work_done(subsystem, note=<what landed>, "
            "problem=<what was being solved>, ruled_out=<a ;; b>)")


def _extra_with_nudge(extra: dict, nudged_after: int) -> dict:
    if nudged_after:
        extra[NUDGED_AFTER] = str(nudged_after)
    return extra


DERIVED = "derived"
AUTHORED = "authored"
ASKED_ONCE = "asked_once"
#: PER SLOT, forced by the common case: the ask exists to get `next` written, so refining `next`
#: while `did` stays derived is the normal outcome. One flag per page would lie about one of them.
SOURCE_KEY = {"did": "did_source", "next": "next_source"}


def frontmatter_in(text: str) -> dict:
    """Every `key: value` line of a page's frontmatter, from text already in hand. THE parser."""
    out: dict = {}
    head = text.partition("\n---\n")[0]
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        if sep and not key.startswith(" ") and key.strip() and key.strip() != "---":
            out[key.strip()] = value.strip()
    return out


def _frontmatter_values(page: Path) -> dict:
    """Every `key: value` line of the frontmatter, streamed from disk (one parser)."""
    return frontmatter_in(_frontmatter_of(page) + "\n---\n")


def asked_once_of(root: Path, project: str, session_id: str) -> bool:
    """Has this session been asked for its arc by ANY trigger?"""
    page = page_of(root, project, session_id)
    return page is not None and _frontmatter_values(page).get(ASKED_ONCE, "") == "yes"


def is_a_promise(next_text: str, next_source: str) -> bool:
    """Is this `next` a commitment somebody MADE? — the ONE definition."""
    text = (next_text or "").strip()
    if not text or is_unauthored(text):
        return False
    return (next_source or AUTHORED) != DERIVED


def source_in(page_text: str, slot: str) -> str:
    """How `slot` got its value: `derived`, `authored`, or `""` when it was never written."""
    return frontmatter_in(page_text).get(SOURCE_KEY.get(slot, slot), "")


def _authored_slots(page: Path) -> dict:
    """The AUTHORED half as it currently stands on the page. Raises if it cannot be read."""
    from engram import schema as _schema
    raw = page.read_text(encoding="utf-8", errors="ignore")
    return {k: (v or "").strip()
            for k, v in _schema.parse_slots("arc", raw).items()}


def nudged_after_of(root: Path, project: str, session_id: str) -> int:
    """The newest completion this session's arc has already asked about. `0` = none yet."""
    page = page_of(root, project, session_id)
    if page is None:
        return 0
    try:
        return int(_frontmatter_values(page).get(NUDGED_AFTER, 0))
    except (TypeError, ValueError):
        return 0


def accounted_at(root: Path, session_id: str) -> int:
    """The newest work-chain `seq` at which the AGENT accounted for this session's arc. `-1` = never."""
    from engram.chain import Chain
    from engram.store import Store
    wc = Chain(Store(root).chain_path("work"))
    return wc.fold(wc.fold_checkpoint("work-arc-confirm"), _CONFIRM_FOLD, dict, _confirm_step).get(session_id, -1)


#: The version of the arc-confirm fold's step — a new one refuses every checkpoint the old step wrote (`Chain.fold`).
_CONFIRM_FOLD = "1"


def _confirm_step(state: dict, e) -> dict:
    """`{session: newest arc-confirm seq}` — the one fact `accounted_at` reads, kept per session."""
    if e.kind == "arc-confirm" and e.page:
        state[e.page] = max(state.get(e.page, -1), e.seq)
    return state


#: how many prompt-time notices may go unanswered before the `Stop` blocks. Two: one can be missed in a
#: turn that was about something else; an arc still behind after a second is being skimmed.
NOTICES_BEFORE_BLOCK = 2

_NOTICES_KEY = "arc_notices"


def arc_call(session_id: str, short: bool = False) -> str:
    """The exact call that updates THIS session's arc — the ONE home of that text. The `Stop` block and the
    prompt-time notice both print it; it names the session because the tool refuses to guess between
    two.
    """
    if short:       # `next` keeps its one instruction: a fresh reader took a bare `next=…` for "more arguments elided"
        return f"engram_arc_so_far(session=\"{session_id}\", next=\"<blocker first>\")"
    return (f"engram_arc_so_far(session=\"{session_id}\", next=\"<blocker first>\"[, did=…][, avoid=…]"
            f"[, confirm=\"did,next\"])")


LATER_ASK_BUDGET_CHARS = 150

#: Per session: which of the arc ask's forms it has been given WHOLE (`internal_store`, machine-local).
_TOLD_KEY = "arc_told"
#: The two forms: the one line at a prompt, and the Stop block.
TOLD_ASK, TOLD_BLOCK = "ask", "block"


def told(root: Path, session_id: str, form: str) -> bool:
    """Has this session been given `form` whole? The full form once a session, the short one after."""
    from engram.sync import internal_store as _internal
    try:
        return form in ((_internal.read(root, _TOLD_KEY) or {}).get(session_id) or [])
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "reading which arc ask forms a session was given", exc, advisory=True)
        return False


def forget_told(root: Path, session_id: str) -> None:
    """The session's context was compacted: what it was told whole is no longer in front of it, so each
    form is said whole once more. Never raises: a record that stays means one short form too many, and
    the short form still carries the call.
    """
    from engram.sync import internal_store as _internal

    def _apply(rec: dict) -> dict:
        rec.pop(session_id, None)
        return rec
    try:
        _internal.update(root, _TOLD_KEY, _apply)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "forgetting which arc ask forms a session was given", exc, advisory=True)


def mark_told(root: Path, session_id: str, form: str) -> None:
    """Record that this session has now been given `form` whole. Never raises: an unrecorded telling is
    told again.
    """
    from engram.sync import internal_store as _internal

    def _apply(rec: dict) -> dict:
        rec[session_id] = sorted(set(rec.get(session_id) or []) | {form})
        return rec
    try:
        _internal.update(root, _TOLD_KEY, _apply)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "recording which arc ask forms a session was given", exc, advisory=True)


def counted_since(root: Path, session_id: str) -> list:
    """The completions that landed after the agent last wrote or confirmed this session's arc AND count
    toward the ask — in chain order. THE ONE LIST: the prompt-time ask (`notice`), its count (`behind`)
    and the Stop block's own line (`draft`) all read it.
    """
    from engram.chain import Chain
    from engram.store import Store
    from engram import work as _work
    chain = Chain(Store(root).chain_path("work"))
    ref = accounted_at(root, session_id)
    since = [d for d in _work.done_of(chain, session_id) if d.seq > ref]
    pages = [d for d in since if d.source == _work.SOURCE_AUTHORED]
    if pages and not _work.has_repository(chain, session_id):
        return since
    return [d for d in since if d.source != _work.SOURCE_AUTHORED]


def behind(root: Path, session_id: str) -> int:
    """How many completions the arc is behind by — `len(counted_since(…))`, the number the ask and the
    block show.
    """
    return len(counted_since(root, session_id))


def written_and_current(root: Path, session_id: str) -> bool:
    """Has the AGENT accounted for this session's arc (`accounted_at`: it named `did`/`next`, or confirmed
    them), with nothing landed since (`behind`)? The once-a-session ask has nothing to ask such a
    session for.
    """
    return accounted_at(root, session_id) >= 0 and behind(root, session_id) == 0


def notices_unanswered(root: Path, session_id: str) -> int:
    """Notices emitted since the arc was last accounted for. A newer `accounted_at` makes the old count
    mean nothing.
    """
    from engram.sync import internal_store as _internal
    try:
        rec = (_internal.read(root, _NOTICES_KEY) or {}).get(session_id) or {}
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "reading the arc notice count", exc, advisory=True)
        return 0
    return int(rec.get("n", 0)) if rec.get("ref") == accounted_at(root, session_id) else 0


def _ask_state(root: Path, session_id: str) -> dict:
    """What the ask has said about THIS state of the arc — `{}` once the arc was written or confirmed since
    (a newer `accounted_at` makes the old record mean nothing: the state starts over).
    """
    from engram.sync import internal_store as _internal
    try:
        rec = (_internal.read(root, _NOTICES_KEY) or {}).get(session_id) or {}
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "reading the arc ask's state", exc, advisory=True)
        return {}
    return dict(rec) if rec.get("ref") == accounted_at(root, session_id) else {}


def _set_ask_state(root: Path, session_id: str, **changes) -> None:
    """Change this session's ask state under the CURRENT `accounted_at` (a record from before the arc was
    last written is dropped first).
    """
    from engram.sync import internal_store as _internal
    ref = accounted_at(root, session_id)

    def _apply(rec: dict) -> dict:
        cur = rec.get(session_id) or {}
        rec[session_id] = {**(cur if cur.get("ref") == ref else {}), **changes, "ref": ref}
        return rec
    try:
        _internal.update(root, _NOTICES_KEY, _apply)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "recording the arc ask's state", exc, advisory=True)


def notice(root: Path, session_id: str, project: str) -> str:
    """THE ASK THAT COSTS NO TURN: one line for the model at `UserPromptSubmit` when completions have
    landed since the arc was last written; `""` when the arc is current. Each said ask is counted.
    """
    counted = counted_since(root, session_id)
    if not counted:
        return ""
    newest = max(d.seq for d in counted)
    state = _ask_state(root, session_id)
    said = int(state.get("n", 0)) + 1
    if newest > int(state.get("seen", -1)):
        _set_ask_state(root, session_id, n=said, seen=newest, turn=False, reminded=False)
    elif state.get("turn") and not state.get("reminded"):
        _set_ask_state(root, session_id, n=said, reminded=True)
    else:
        return ""
    if told(root, session_id, TOLD_ASK):
        return (f"\U0001f9e0 engram · arc: {len(counted)} completion(s) since you last wrote it — "
                f"{arc_call(session_id, short=True)}")
    mark_told(root, session_id, TOLD_ASK)
    return (f"\U0001f9e0 engram · arc: {len(counted)} completion(s) since you last wrote it — update it in this turn:\n"
            f"   {arc_call(session_id)}")


def turn_ended(root: Path, session_id: str) -> None:
    """The Stop hook ran for this session: a WHOLE TURN has ended. Recorded only while an ask is waiting
    for its answer, so a turn end with nothing asked writes nothing. It is what makes the reminder due —
    and why a second prompt inside one turn is never asked again: no turn has ended between the two.
    """
    state = _ask_state(root, session_id)
    if "seen" in state and not state.get("turn"):
        _set_ask_state(root, session_id, turn=True)


def block_asked(root: Path, session_id: str) -> None:
    """A Stop block has just asked for the arc, and A BLOCK IS ITS OWN ASK: it announces everything that
    has landed, so the count of said asks starts over, the next prompt does not repeat it, and it gets
    no reminder. Something new landing after it is asked for as always.
    """
    counted = counted_since(root, session_id)
    seen = max([d.seq for d in counted] + [int(_ask_state(root, session_id).get("seen", -1))])
    _set_ask_state(root, session_id, n=0, seen=seen, turn=False, reminded=True)
    mark_told(root, session_id, TOLD_BLOCK)        # the next block of this session is the short one (`draft(short=)`)


def boundary(root: Path, session_id: str, project: str):
    """The completion this session owes an arc for, or `None`. The gate's ONLY trigger."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import work as _work
    everything = _work.done_of(Chain(Store(root).chain_path("work")), session_id)
    done = [d for d in everything if d.source == _work.SOURCE_DECLARED]
    stamp = nudged_after_of(root, project, session_id)
    if done and max(done, key=lambda d: d.seq).seq > stamp:
        return max(done, key=lambda d: d.seq)
    ref = accounted_at(root, session_id)          # once — inside the comprehension it ran per completion
    unaccounted = [d for d in everything if d.source != _work.SOURCE_AUTHORED and d.seq > ref]
    if unaccounted and notices_unanswered(root, session_id) >= NOTICES_BEFORE_BLOCK:
        newest = max(unaccounted, key=lambda d: d.seq)
        if newest.seq > stamp:
            return newest
    derived = _work.derive_completion(root, session_id, project)
    if derived is not None and derived.seq > stamp:
        if derived.source == _work.SOURCE_AUTHORED:
            return None
        return derived
    return None


def proposed(root: Path, session_id: str, finished=None) -> dict:
    """The SEALED candidates for `did` and `next` — `""` where there is genuinely no candidate."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import work as _work
    chain = Chain(Store(root).chain_path("work"))
    done_now = {d.subsystem for d in _work.done_of(chain, session_id)}
    still_open = [c for c in _work.claims_of(chain, session_id)
                  if c.subsystem not in done_now and _work.has_declared_intent(c.claim)]

    did = "; ".join(_completions(root, session_id))
    if not did and finished is not None:
        did = f"finished {finished.subsystem}"

    carried = [promise for _name, promise in _work.carried_of(chain, session_id) if promise]
    if carried:
        nxt = carried[-1]
    elif still_open:
        nxt = f"{still_open[0].subsystem} — {still_open[0].claim}"
    else:
        nxt = ""
    return {"did": did, "next": nxt}


ASK_BUDGET_CHARS = 1400

ARC_GATE_BUDGET_S = 20.0

#: Emitted when the gate abandoned its refresh. In normal operation these would say the budget is too
#: tight, and that is read from their COUNT (`telemetry.summary()["arc_gate_degraded"]`):
#: recording without aggregating would leave the condition unmeasurable, as if it had been forgotten.
DEGRADED_EVENT = "arc-gate-degraded"

#: How much of each slot the ask shows. Enough to recognise a stale draft, not enough to flood.
SLOT_PREVIEW_CHARS = 220


def _preview(text: str, limit: int = SLOT_PREVIEW_CHARS) -> str:
    """The head of a slot, with its true size named so nobody mistakes the preview for the whole."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return f"{text[:limit]}… [{len(text):,} chars total]"


def draft(root: Path, session_id: str, project: str, finished=None, short: bool = False) -> str:
    """The ASK — over an arc that is ALREADY WRITTEN, so it asks me to REFINE, not to compose."""
    page = page_of(root, project, session_id)
    body = page.read_text(encoding="utf-8", errors="ignore") if page is not None else ""
    slots = _authored_slots(page) if page is not None else {}

    def _shown(slot: str, placeholder: str) -> tuple[str, str]:
        """(text to show, how it got there) — the page is the source, never a re-derivation."""
        text = (slots.get(slot) or "").strip()
        src = source_in(body, slot)
        if not text or is_unauthored(text):
            return placeholder, ""
        return text, src

    # at a DERIVED completion (a commit, an authored page) the reason and the dead ends are not
    # on the chain; asking for them here, while the context is live, is what turns the completion into a frame.
    from engram import work as _work
    _mark = (f"  {MARK_ASK}\n" if finished is not None
             and getattr(finished, "source", "") in (_work.SOURCE_COMMIT, _work.SOURCE_AUTHORED) else "")
    did_draft, did_src = _shown("did", "<what this session was actually about>")
    next_draft, next_src = _shown(
        "next", "<the one thing the next session should do first, blocker first>")

    if finished is not None:
        opening = (f"you just finished **{finished.subsystem}**"
                   + (f" ({finished.note})" if finished.note else "") + ".")
        closing = "Nothing else will ask again until you finish something new."
    else:
        # The FLOOR. Honest about why it is speaking: no completion was ever declared, so this is
        # the one moment the design has left to ask, and it will not come round again.
        opening = ("you have been working and have marked nothing finished, so this is the ONE "
                   "ask this session gets.")
        closing = ("This will not ask again this session. If you finish something later, that "
                   "completion earns its own ask.")

    _derived = [n for n, src in (("did", did_src), ("next", next_src)) if src == DERIVED]
    if _derived:
        state = (f"`{'` and `'.join(_derived)}` below "
                 f"{'are' if len(_derived) > 1 else 'is'} **DERIVED** — engram proposed "
                 f"{'them' if len(_derived) > 1 else 'it'} from sealed evidence and nobody has stood "
                 f"behind {'them' if len(_derived) > 1 else 'it'} yet.")
    else:
        state = "Both slots are already authored — amend them only if they are now wrong."

    _since = 0
    try:
        _since = behind(root, session_id)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "counting completions since the arc was accounted for", exc,
                        advisory=True)
        _since = 0

    # what the model-only channel could NOT hand back. ⛔ A COUNT, never the
    # sentences: this block renders in the USER's terminal, once flooded with text meant for the
    # model, and the prose already has a channel that reaches the model and nobody else.
    _unsaid = 0
    try:
        from engram import lessons as _lessons
        _unsaid = _lessons.undelivered(root, session_id)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("arc", "counting lessons the nudge could not deliver", exc, advisory=True)
        _unsaid = 0
    _lesson_line = (f"  \U0001f4a1 {_unsaid} lesson(s) you voiced are still unsaved \u2014 "
                    f"engram_save(kind=\"gotcha\", \u2026) while you still hold them.\n"
                    if _unsaid else "")

    if page is not None and page.exists():
        _delta = (f" · {_since} completion(s) since the arc was last updated" if _since else "")
        return (
            f"\U0001f9e0 engram · AGENT: {opening} Update the session "
            f"arc{_delta}.\n"
            f"  {page}\n"
            # the session is NAMED. With two sessions live in one project the tool refuses a call
            # that leaves it out, so the call printed here must run as printed.
            f"  {arc_call(session_id)}\n"
            + ("" if short else
               "  Slots left out are carried unchanged; confirm records that they were checked and "
               "still hold. Read the page only if needed.\n")
            + (f"  \u26a0\ufe0f `{'` and `'.join(_derived)}` "
               f"{'are' if len(_derived) > 1 else 'is'} still DERIVED - engram proposed "
               f"{'them' if len(_derived) > 1 else 'it'} and nobody has stood behind "
               f"{'them' if len(_derived) > 1 else 'it'} yet.\n" if _derived else "")
            + ("" if short else
               f"  No MCP? engram arc-so-far --session {session_id} … — SINGLE-quote every slot: "
               f"inside double quotes the shell EXECUTES backticks in the prose.\n")
            + _mark
            + _lesson_line)

    return (
        f"\U0001f9e0 engram · AGENT: {opening}\n\n"
        f"Your arc is already written: what you touched, what you produced and what is unresolved "
        f"are derived on the page, and `did`/`next` are PREFILLED. {state}\n\n"
        f"Refine or confirm them now, while you still hold the context:\n\n"
        f"  did:  {_preview(did_draft)}\n"
        f"  next: {_preview(next_draft)}\n"
        f"  (both in full: {page.name if page is not None else 'the arc page'})\n\n"
        f"    engram arc-so-far --session {session_id} "
        f"--priority high|low|deferred --priority-source stated|inferred\n\n"
        # naming one flag is now a complete command, so say so — the whole point of that
        # fix was that the cost of ANSWERING this became load-bearing once the ask fires more often.
        f"Add `--did`/`--next` ONLY to change them — every slot you leave out is carried "
        f"unchanged. `next` is the first thing the next session reads: lead with the blocker, "
        f"and name what NOT to re-do.\n"
        + _mark
        + _lesson_line +
        f"{closing}"
    )


def refresh_lock_path(root: Path, session_id: str) -> Path:
    """The per-session lock a detached refresh holds: one refresh per session at a time."""
    from engram.store import Store
    return Store(root).root / ".locks" / f"arc-refresh-{session_id}.lock"


def refresh(root: Path, session_id: str, project: str) -> bool:
    """`engram arc-refresh` — the detached half of a `Stop` that asks nothing. Takes the session's lock
    without waiting; when another refresh holds it, stands down (`False`) — that one is writing a fresh
    arc already.
    """
    from engram.chain import _try_lock
    lock = refresh_lock_path(root, session_id)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+", encoding="utf-8") as held:
        if not _try_lock(held):
            return False
        ensure(root, session_id, project, nudged_after=0, asked=False)
        return True


def ensure(root: Path, session_id: str, project: str,
           nudged_after: int = 0, asked: bool = False) -> "Path | None":
    """Create or REFRESH this session's arc: derived half fresh, authored half never touched."""
    try:
        return write(root, session_id, project, nudged_after=nudged_after,
                     asked=asked,
                     propose=lambda: proposed(root, session_id))
    except Exception as exc:                      # noqa: BLE001 — a hook may never break the session
        _logs.swallowed("arc", "refreshing this session's arc at a turn boundary", exc)
        return None


def derive(root: Path, session_id: str, project: str, closing_at: str | None = None) -> dict:
    """Every DERIVED arc field, from sealed sources only. Raises on an unknown session."""
    record = _session_record(root, session_id)
    # ONE scan, shared. Two call sites re-deriving the same set was half the cost of this function.
    pages = _pages_of_session(root, session_id)
    return {"session": session_id,
            "project": record.project or project,
            "started": record.start,
            "ended": ended_key(closing_at or record.end or _now_iso()),
            "shape": _shape(session_id),
            "touched": _touched(root, session_id),
            "open": _open_anchors(root, record.project or project),
            "completed": _completions(root, session_id),
            "at_write": at_write(root),
            "produced": _produced(root, record, session_id, pages),
            "decisions": _decisions(root, session_id, record.project or project, pages)}


#: How many DEAD ENDS an arc keeps. Same discipline as `ALSO_CAP`, same reason: twelve is a backlog.
AVOID_CAP = 3


#: How many `also` items an arc keeps. Bounded for the same reason as `COMPLETED_CAP`: a long session
#: must hand over a HANDOVER, not a backlog — the failure this whole format exists to prevent.
ALSO_CAP = 3


def _bounded_also(also: str, project: str = "") -> str:
    """The first `ALSO_CAP` items — and when more were written, a POINTER instead of silence."""
    items = [i.strip() for i in (also or "").split("|") if i.strip()]
    kept = items[:ALSO_CAP]
    if len(items) > ALSO_CAP and project:
        from engram import superarc as _sa
        kept.append(f"+{len(items) - ALSO_CAP} more owed — walk [[{_sa.page_name(project)}]]")
    return " | ".join(kept)


def at_write(root: Path) -> dict:
    """The COUNTS that were true when the arc was written — cheap facts, re-derivable in one command."""
    out: dict = {}
    try:
        out["pages"] = sum(1 for _ in (Path(root) / "pages").glob("*.md"))
    except OSError:
        pass
    try:
        from engram.chain import Chain
        from engram.store import Store
        seq, _prev = Chain(Store(root).log_path)._head()
        if seq:
            out["chain"] = seq
    except Exception:                             # silent-ok: a missing count is omitted, not faked
        pass
    try:
        from engram import unlanded as _unl
        if (sha := _unl._git(Path.cwd(), "rev-parse", "--short", "HEAD")):
            out["head"] = sha
    except Exception:            # silent-ok: no repo, or git unreadable — the key is then ABSENT,
        pass                     # which is the honest answer and what the caller renders as nothing
    return out


def _at_write_line(snapshot: dict) -> str:
    """`pages=1424 · chain=5871 · head=5f167ca`, or `""` when nothing could be read."""
    return " · ".join(f"{k}={v}" for k, v in snapshot.items() if v is not None and v != "")


#: The frontmatter keys `_frontmatter` renders from a derivation — what `carried` copies forward verbatim.
DERIVED_KEYS = ("session", "started", "ended", "shape", "produced", "at_write", "completed", "touched", "open")


def carried(page: Path, project: str) -> dict:
    """An UPDATE to an arc that exists carries its derived frontmatter forward VERBATIM instead of deriving
    it again (`derive` was 22.8 s of a 69 s arc save). The fresh derivation runs in the background
    (`arc-derive`, drained by `pending.drain` through `refresh`). `_frontmatter` renders this form as it
    was written.
    """
    fm = _frontmatter_values(page)
    links = [x.strip() for x in fm.get("links", "").strip("[]").split(",") if x.strip()]
    return {"_carried": {k: fm[k] for k in DERIVED_KEYS if fm.get(k)}, "project": project,
            "session": fm.get("session", ""), "started": fm.get("started", ""), "decisions": links}


def _frontmatter(derived: dict) -> dict:
    """The derived fields as flat frontmatter — rendered, never asked."""
    if "_carried" in derived:                         # carried forward as written, re-derived in the background
        return dict(derived["_carried"])
    shape, produced = derived["shape"], derived["produced"]
    out = {
        "session": derived["session"],
        "started": derived["started"],
        "ended": derived["ended"],
        "shape": f"{shape['instructions']} instructions · {shape['commands']} commands · "
                 f"{shape['events']} events",
        "produced": (str(produced["at_least"]) if not produced["incomplete"]
                     else f"at least {produced['at_least']} (incomplete — {produced['blind_to']})"),
    }
    if (_snap := _at_write_line(derived.get("at_write") or {})):
        out["at_write"] = _snap
    if derived.get("completed"):
        out["completed"] = " · ".join(derived["completed"])
    if derived["touched"]:
        out["touched"] = ", ".join(derived["touched"])
    if derived["open"]:
        out["open"] = f"{len(derived['open'])} unresolved"
    return out


def write(root: Path, session_id: str, project: str, did: str | None = None,
          next_: str | None = None, priority: str | None = None,
          priority_source: str | None = None, tripwire: str | None = None,
          closes: str | None = None, derived: dict | None = None, nudged_after: int = 0,
          also: str | None = None, avoid: str | None = None,
          propose: "Callable[[], dict] | None" = None, asked: bool = False,
          confirmed: str | None = None) -> Path:
    """Write this session's arc: AUTHORED slots + DERIVED frontmatter. Returns the page path."""
    from engram import authoring
    derived = derived or derive(root, session_id, project=project)
    nudged_after = nudged_after or nudged_after_of(root, project, session_id)
    _named = {"did": did is not None, "next": next_ is not None}
    _state: tuple[dict, dict] | None = None
    _inherited: "Path | None" = None           # the predecessor arc this one was seeded from

    def _page_state() -> tuple[dict, dict]:
        """The page as it stands: authored slots, and frontmatter. Read at most ONCE."""
        nonlocal _state, _inherited
        if _state is None:
            existing = page_of(root, project, session_id)
            if existing is None and (_pred := _predecessor_arc(root, project, session_id)) is not None:
                existing = _inherited = _pred
            _state = ((_authored_slots(existing), _frontmatter_values(existing))
                      if existing is not None else ({}, {}))
        return _state

    def _carry(value: str | None, key: str, fallback: str = "") -> str:
        if value is not None:
            return value
        return _page_state()[0].get(key) or fallback

    did = _carry(did, "did", UNAUTHORED)
    next_ = _carry(next_, "next", UNAUTHORED)
    priority = _carry(priority, "priority", _PENDING_PRIORITY)
    priority_source = _carry(priority_source, "priority_source", "inferred")
    also = _carry(also, "also")
    avoid = _carry(avoid, "avoid")
    tripwire = _carry(tripwire, "tripwire")
    closes = _carry(closes, "closes")
    _page_state()
    if _inherited is not None:
        # The predecessor's OWN `closes` was about ITS predecessors; this arc closes the predecessor's arc itself.
        # `closes` declares `links_to="arc"`, so the link back is folded for free, and the superarc's
        # `claimed_by` then shows that `next` as claimed rather than owed twice.
        _given = [x.strip() for x in (closes or "").split(",") if x.strip()]
        _carried = [x.strip() for x in _page_state()[0].get("closes", "").split(",") if x.strip()]
        closes = ", ".join([x for x in _given if x not in _carried] + [_inherited.stem])

    asked = asked or (_inherited is None and _page_state()[1].get(ASKED_ONCE, "") == "yes")
    _sources: dict[str, str] = {}
    _cand: dict | None = None
    for _slot, _current in (("did", did), ("next", next_)):
        _prior = _page_state()[1].get(SOURCE_KEY[_slot], "")
        if _named[_slot]:
            _sources[SOURCE_KEY[_slot]] = AUTHORED
            continue
        if _prior == AUTHORED:
            _sources[SOURCE_KEY[_slot]] = AUTHORED
            continue
        if propose is not None:
            if _cand is None:
                _cand = propose() or {}
            if (_text := (_cand.get(_slot) or "").strip()):
                if _slot == "did":
                    did = _text
                else:
                    next_ = _text
                _sources[SOURCE_KEY[_slot]] = DERIVED
                continue
        # ⛔ No candidate: the slot stays DECLARED ABSENT and carries NO tag. `""` from `source_in`
        # must keep meaning *never written* — collapsing it into `derived` would lose the declared
        # miss at exactly the point this design touches.
        if _prior:
            _sources[SOURCE_KEY[_slot]] = _prior
    # `priority` and `priority_source` are a CLOSED SET each, refused at write. The
    # default is `inferred` and that is the honest one — a `stated` priority is a claim about what the
    # USER said, and defaulting to it would let my own reading silently outrank them.
    values = {"did": did, "next": next_, "priority": priority,
              "priority_source": priority_source or "inferred"}
    if (also := _bounded_also(also, derived["project"])):
        values["also"] = also
    # ⛔ No superarc pointer here, unlike `also`: an unlisted dead end is not OWED work waiting
    # somewhere, it is simply a warning that did not fit. Pointing at a page that does not carry it
    # would be a promise the superarc cannot keep.
    if (avoid := " | ".join([i.strip() for i in (avoid or "").split("|") if i.strip()][:AVOID_CAP])):
        values["avoid"] = avoid
    if tripwire:
        values["tripwire"] = tripwire
    if closes:
        values["closes"] = closes
    _page = authoring.save_typed(root, "arc", values, project=derived["project"],
                                links=list(derived.get("decisions") or []),
                                extra={**_extra_with_nudge(_frontmatter(derived), nudged_after),
                                       **({ASKED_ONCE: "yes"} if asked else {}),
                                       **({"confirmed": confirmed} if confirmed else {}),
                                       **_sources},
                                name=page_id(derived["project"], derived["started"],
                                             derived["session"]), writer="producer")
    from engram import pending as _pending
    _pending.enqueue(root, Path(_page).stem, ["superarc"], project=derived["project"])
    _pending.kick(root)
    return _page
