"""SESSION FRAMES — a transcript becomes a GRAPH of closed subarcs."""
from __future__ import annotations

from engram import portable as _portable_rename

from engram import ids as _ids

import re as _re

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from engram import naming
from engram import paths as _paths
from engram.store import Store
from engram.paths import atomic_write, atomic_write_stream
from engram import pending as _pending


#: Mirrors `atomize`'s existing `min_atom_chars`. A guard, explicitly NOT a cap: frames per session are
#: never capped — a debugging session SHOULD yield more than a design session,
#: and the count falls out of the work.
MIN_FRAME_CHARS = 120


_SPAN = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*\|\s*(.*)$")

_TURN = re.compile(r"^###\s+(.*?)\s+·\s+(user|assistant|tool)\b(.*)$", re.I)

#: A tool's INPUT inside a turn, as `digest._render_turn` writes it: `**input**`, then the input as JSON in a fence.
#: ONE pattern for both of its readers — `parse_page` reads a session's own marks with it, and `opened` what a turn too
#: large to print was.
TOOL_INPUT = re.compile(r"\*\*input\*\*\s*```\s*(\{.*?\})\s*```", re.S)


def _role_and_tool(m: "re.Match") -> "tuple[str, str]":
    """`(role, tool)` from the first line of a DISCUSSION's turn (`_TURN`) — the tool only on a tool's
    turn, which is the turn that names one.
    """
    role = m.group(2).lower()
    return role, (m.group(3).strip().lstrip("·").strip() if role == "tool" else "")

#: The deterministic anti-templating check: a PROBLEM naming nothing specific is refused, not
#: tuned. A frame whose problem could belong to any session is worthless.
_CONCRETE = re.compile(
    r"[A-Z]{2,}-[A-Z0-9-]+"
    r"|\.?\b[\w./-]*[a-z][\w./-]*\.[a-z]{2,8}\b"
    r"|\b(?:Dockerfile|Makefile|Procfile)\b"                        # bare conventional filenames
    r"|(?:^|\s)\.[a-z]{2,10}\b"                                     # a dotfile: .env, .gitignore
    r"|`[^`]+`"                                                    # quoted as code
    r"|\b\d[\d,._]*\b"                                             # a number
    r"|\b_?[a-z]+_[a-z_]+\b"                                       # snake_case
    r"|\b[a-z]+[A-Z][a-zA-Z]+\b"                                   # camelCase / PascalCase
    r"|\b[A-Z]{3,}\b"                                              # SIGSEGV, JSON, MCP
    r"|\b[a-z_]+\(\)"                                              # a symbol
    r"|/[a-z0-9._/-]{4,}")                                         # a path


CONCRETE_REQUIREMENT = (
    "It MUST NAME something specific from this session — a file, a symbol, an identifier, a path, a "
    "number, or a `quoted` term. A sentence that could describe any session is REFUSED.")


def concrete(problem: str) -> bool:
    """Does this `problem` name anything specific to its session? Refuse it if not."""
    return bool(_CONCRETE.search(problem or ""))


FRAMING_MAX_ATTEMPTS = 3

#: Where the per-session attempt tally lives. `internal_store` is *"per-machine state that is never
#: surfaced and never syncs"* — exactly this fact's shape, and it already exists, so no new sidecar
#: and no new mechanic.
_ATTEMPTS_KEY = "framing_attempts"


#: the cause an attempt carries when it was charged as a bare number, by a release that kept none.
NOT_KEPT = "not-kept"

#: WHY an attempt produced nothing: the declared set, each with the words a report says it in. An attempt
#: is charged with one of these keys, and nothing else is read back as a cause.
ATTEMPT_CAUSES = {
    "no-turns": "there was no conversation text to read",
    "no-candidates": "no stretch of the session qualified for a frame",
    "model-said-none": "the model answered that nothing was settled",
    "empty-reply": "the model's reply was empty",
    "unreadable-reply": "the model's reply could not be read",
    "frames-refused": "every frame the model drafted was refused as incomplete or too general",
    "no-kind": "the model named no kind that can be saved",
    "not-saved": "the engram the model drafted could not be saved",
    NOT_KEPT: "charged before causes were kept",
}


def _attempt_list(value) -> list[dict]:
    """One tally entry as its attempts. A bare number `n`, as older releases wrote it, is `n` attempts
    whose time and cause were not kept.
    """
    if isinstance(value, list):
        return [a for a in value if isinstance(a, dict)]
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        n = 0
    return [{"at": "", "why": NOT_KEPT} for _ in range(n)]


def attempts_of(root, session_id: str, *, key: str = _ATTEMPTS_KEY) -> list[dict]:
    """Each attempt that produced NOTHING, oldest first: `{"at": <UTC time>, "why": <ATTEMPT_CAUSES key>}`.
    Empty once an attempt succeeds.
    """
    from engram.sync import internal_store as _internal
    try:
        return _attempt_list((_internal.read(root, key) or {}).get(session_id))
    except Exception:                      # silent-ok: an unreadable tally must not block framing
        return []


def framing_attempts(root, session_id: str, *, key: str = _ATTEMPTS_KEY) -> int:
    """How many times framing this session produced NOTHING. `0` once it succeeds."""
    return len(attempts_of(root, session_id, key=key))


def given_up(root) -> dict[str, dict[str, list[dict]]]:
    """What used all `FRAMING_MAX_ATTEMPTS` and is no longer tried, with its attempts: `{"sessions": {id:
    [...]}, "frames": {name: [...]}}`. A frame whose page is gone is not in it.
    """
    from engram.sync import internal_store as _internal
    out: dict[str, dict[str, list[dict]]] = {"sessions": {}, "frames": {}}
    for group, key in (("sessions", _ATTEMPTS_KEY), ("frames", DISTIL_ATTEMPTS_KEY)):
        for name, value in (_internal.read(root, key) or {}).items():
            tried = _attempt_list(value)
            if len(tried) < FRAMING_MAX_ATTEMPTS:
                continue
            if group == "frames" and not (Path(root) / "pages" / f"{name}.md").exists():
                continue
            out[group][name] = tried
    return out


def reopen_given_up(root, reason: str) -> dict[str, int]:
    """ANOTHER ROUND for everything `given_up` names, once and out loud. A frame's attempts are forgotten,
    so `undistilled` offers it again; a session goes through `reopen`. Explicit by design: nothing calls
    it on a schedule, because the cap is what bounds the loop.
    """
    from engram.sync import internal_store as _internal
    from engram import logs as _logs
    found = given_up(root)
    names = set(found["frames"])
    if names:
        _internal.update(root, DISTIL_ATTEMPTS_KEY, lambda rec: {k: v for k, v in rec.items() if k not in names})
        _logs.get("frames").warning("gave %d frame(s) that used all their attempts another round: %s", len(names), reason)
    queued = sum(1 for sid in found["sessions"] if reopen(root, sid, reason))
    return {"sessions": len(found["sessions"]), "queued": queued, "frames": len(names)}


def _reset_framing_attempts(root, session_id: str) -> None:
    """Forget this session's failed attempts: its page grew, so the next pass is over new material."""
    from engram.sync import internal_store as _internal
    try:
        _internal.update(root, _ATTEMPTS_KEY, lambda rec: {k: v for k, v in rec.items() if k != session_id})
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", "resetting framing attempts", exc, advisory=False)


def _record_page_bytes(root, session_id: str, size: int) -> None:
    """The page size this pass read, so `page_grew` can tell new material from the same."""
    from engram.sync import internal_store as _internal
    try:
        _internal.update(root, _PAGE_BYTES_KEY, lambda rec: {**rec, session_id: int(size)})
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", "recording the framed page size", exc, advisory=False)


def page_rewritten(root, page: Path, before: int) -> None:
    """A page rewritten with no new turn in it: the size the last framing pass read follows it, when that
    pass had read all of it. Else a longer page would read as grown (`page_grew`) and be framed again,
    for money.
    """
    session_id = next((ln.split(":", 1)[1].strip() for ln in _paths.read_frontmatter(page).splitlines()
                       if ln.startswith("session:")), "")
    if page.name.startswith("discussion-") and session_id and framed_page_bytes(root, session_id) == before:
        _record_page_bytes(root, session_id, page.stat().st_size)


def record_framing_attempt(root, session_id: str, *, wrote: int, key: str = _ATTEMPTS_KEY,
                           why: str = NOT_KEPT) -> int:
    """Record one framing attempt. `wrote=0` counts against the cap; anything else CLEARS it."""
    from engram.sync import internal_store as _internal
    try:
        n = 0

        def _apply(rec: dict) -> dict:
            nonlocal n
            if wrote:
                rec.pop(session_id, None)
            else:
                tried = _attempt_list(rec.get(session_id))
                tried.append({"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "why": why if why in ATTEMPT_CAUSES else NOT_KEPT})
                n = len(tried)
                rec[session_id] = tried
            return rec

        _internal.update(root, key, _apply)
        return n
    except Exception as exc:               # a tally that cannot be written must not fail the framing
        from engram import logs as _logs
        _logs.swallowed("frames", "recording a framing attempt", exc, advisory=False)
        return 0


def page_lines(fh):
    """The page's lines from an OPEN file, split exactly as `str.splitlines` splits its text."""
    for raw in fh:
        yield from raw.splitlines()


def turns_from_page(text: str) -> list[tuple[str, str]]:
    """`(role, text)` per turn, parsed out of a `discussion` page we wrote ourselves — `parse_page` over
    its text.
    """
    return parse_page((text or "").splitlines())[0]


_DONE_OK = re.compile(r"(?m)^work-done \S+ ")
_SAVED = re.compile(r"saved \[\[([^\]]+)\]\]")


def parse_page(lines, adapter=None) -> "tuple[list[tuple[str, str]], list[dict]]":
    """THE page parser: `(turns, markers)` from a `discussion` page's LINES, in ONE pass."""
    import json
    names = getattr(adapter, "MARKER_TOOLS", {}) or {}
    turns: list[tuple[str, str]] = []
    out: list[dict] = []
    role: str | None = None
    kind = None
    buf: list[str] = []

    def _flush():
        if role is not None:
            turns.append((role, "\n".join(buf).strip()))
        if kind is None:
            return
        body = "\n".join(buf)
        inp_m = TOOL_INPUT.search(body)
        outp = body.split("**output**", 1)[1] if "**output**" in body else ""
        try:
            inp = json.loads(inp_m.group(1)) if inp_m else {}
        except ValueError:                  # silent-ok: an unparseable input is simply not a marker
            inp = {}
        turn = len(turns) - 1
        if kind == "done" and _DONE_OK.search(outp) and str(inp.get("note", "")).strip():
            ro = str(inp.get("ruled_out") or "")
            out.append({"turn": turn, "kind": "done", "subsystem": str(inp.get("subsystem", "")),
                        "note": str(inp["note"]).strip(), "problem": str(inp.get("problem") or "").strip(),
                        "ruled_out": [x.strip() for x in ro.split(";;") if x.strip()]})
        elif kind == "save" and (saved := _SAVED.search(outp)):
            out.append({"turn": turn, "kind": "save", "engram": saved.group(1)})

    for line in lines:
        m = _TURN.match(line)
        if m:
            _flush()
            (role, tool), buf = _role_and_tool(m), []
            kind = names.get(tool) if names else None
            continue
        if role is not None:
            buf.append(re.sub(r"^>\s?", "", line))
    _flush()
    return turns, out


def parse_ranges(spec: str, n_turns: int) -> list[tuple[int, int]]:
    """`12-19, 44-51` → resolved, in-bounds ranges. An unresolvable range refuses its frame."""
    out: list[tuple[int, int]] = []
    for part in (spec or "").split(","):
        m = re.match(r"\s*(\d+)\s*-\s*(\d+)\s*$", part) or re.match(r"\s*(\d+)\s*$", part)
        if not m:
            continue
        a = int(m.group(1))
        b = int(m.group(2)) if m.lastindex == 2 else a
        a, b = max(0, min(a, b)), min(n_turns - 1, max(a, b))
        if a <= b:
            out.append((a, b))
    return out


def frame_name(session_id: str, ranges: list[tuple[int, int]], problem: str,
               project: str = "", started: str = "") -> str:
    """`frame-<project>-<YYYYMMDD-HHMMSS>-<session8>-<contenthash8>`."""
    digest = hashlib.sha256(f"{session_id}|{ranges}|{problem}".encode()).hexdigest()[:8]
    return _ids.page_id("frame", project, started, session_id, digest)


_JUDGED_KEY = "framing_judged"
_REMAINING_KEY = "framing_remaining"


def judged_keys(root, session_id: str) -> list[str]:
    """The `segments.segment_key`s framing already judged for this session."""
    from engram.sync import internal_store as _internal
    try:
        return list((_internal.read(root, _JUDGED_KEY) or {}).get(session_id, []))
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", "reading judged segments", exc, advisory=True)
        return []


def remaining(root, session_id: str) -> int:
    """Candidates the last pass left for the next one. `0` when none, or never built."""
    from engram.sync import internal_store as _internal
    try:
        return int((_internal.read(root, _REMAINING_KEY) or {}).get(session_id, 0))
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", "reading remaining candidates", exc, advisory=True)
        return 0


def reopen(root, session_id: str, reason: str) -> bool:
    """RE-OPEN a session for framing, once and out loud. Returns whether a framing job was queued."""
    from engram.sync import internal_store as _internal
    from engram import logs as _logs
    for key in (_JUDGED_KEY, _REMAINING_KEY, _ATTEMPTS_KEY, _PAGE_BYTES_KEY):
        _internal.update(root, key, lambda rec, _k=key: {k: v for k, v in rec.items() if k != session_id})
    _logs.get("frames").warning("re-opened session %s for framing: %s", session_id[:8], reason)
    from engram import frames_gate as _gate, session as _session
    from engram.store import Store
    # THE ONE DOOR to a session's project; this re-derived it beside the door.
    project = _session.project_for_session(root, session_id)
    if not project:
        page = next(Store(root).pages_dir.glob(f"discussion-*{session_id[:8]}*.md"), None)
        m = re.search(r"^projects:\s*\[?([^,\]\n]+)", _paths.read_frontmatter(page), re.M) if page else None
        project = m.group(1).strip() if m else ""
    return _gate.queue_session(root, session_id, project, problem=f"re-opened: {reason}")


def record_judged(root, session_id: str, keys: list[str], left: int) -> None:
    """Add this pass's judged keys and set what remains — two small records, one per fact."""
    from engram.sync import internal_store as _internal
    try:
        def _add(rec: dict) -> dict:
            rec[session_id] = sorted(set(rec.get(session_id, [])) | set(keys))
            return rec

        def _left(rec: dict) -> dict:
            if left:
                rec[session_id] = int(left)
            else:
                rec.pop(session_id, None)
            return rec
        if keys:
            _internal.update(root, _JUDGED_KEY, _add)
        _internal.update(root, _REMAINING_KEY, _left)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", "recording judged segments", exc, advisory=False)


#: the byte size of the discussion page the last framing pass read, per session (`internal_store`).
_PAGE_BYTES_KEY = "framing_page_bytes"


def _page_of(store: "Store", session_id: str) -> "Path | None":
    """The discussion page stamped `session: <session_id>`, or None (the same lookup `build` makes)."""
    return next((p for p in store.pages_dir.glob("discussion-*.md")
                 if f"session: {session_id}" in _paths.read_head(p, 400)), None)


def framed_page_bytes(root, session_id: str) -> "int | None":
    """The page size the last framing pass read. `None` = never recorded (framed before the size was kept)
    — CANNOT SAY.
    """
    from engram.sync import internal_store as _internal
    try:
        v = (_internal.read(root, _PAGE_BYTES_KEY) or {}).get(session_id)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", "reading the framed page size", exc, advisory=True)
        return None
    return int(v) if v is not None else None


def page_grew(root, store: "Store", session_id: str, page: "Path | None" = None) -> bool:
    """Is the page LARGER than the one the last framing pass read? No record ⇒ no (cannot say), so a corpus
    framed before this shipped is not re-framed all at once.
    """
    seen = framed_page_bytes(root, session_id)
    if seen is None:
        return False
    page = page or _page_of(store, session_id)
    try:
        return page is not None and page.stat().st_size > seen
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("frames", f"sizing the page of {session_id[:8]}", exc, advisory=True)
        return False


def needs_framing(root, store: "Store", session_id: str, through: str = "", page: "Path | None" = None) -> bool:
    """The ONE answer to *"should this session be framed (again)?"*: never framed up to its head, OR an
    earlier pass left candidates, OR the page GREW since the last pass — a checkpoint framed it, and the
    session went on. `framable`, the drain and `digest.page_from_trace` all ask this.
    """
    return (not existing_for(store, session_id, through=through) or remaining(root, session_id) > 0
            or page_grew(root, store, session_id, page))


def _arc_of(root: Path, project: str, session_id: str) -> "Path | None":
    """This session's arc page (`arc.page_of`, a glob on the name), or None."""
    from engram import arc as _arc
    return _arc.page_of(root, project, session_id)


def _default_llm(root: Path):
    """The configured provider. `None` when there is no key — the job then declares itself UNAVAILABLE
    rather than emitting a degraded frame (under `minimal`, session-frames produce NAVIGATION, not
    frames; a slotless `session-frame` would break the schema contract).
    """
    from engram import config, llm
    if not config.load(root).enables("llm"):
        return None
    return lambda prompt, op: llm.complete(prompt, store_root=root, op=op)      # no default op


MAX_FRAMES_PER_SESSION = 25


#: 🔧 THE `[frames]` SECTION — every tunable of frame production, its default and what it MEANS.
#: ONE home: `init` writes it and `config-set` re-renders it through `config.section_block`, and
#: `settings()` validates it. Written COMMENTED at the defaults.
SETTINGS: tuple[tuple[str, int, str], ...] = (
    ("session_budget_share", 25,
     "The most of the daily LLM token budget (llm_tokens_per_day) that framing ONE session may spend in one "
     "pass, in percent. Framing stops before it and resumes on the next pass, so a long session is framed "
     "progressively instead of starving the others."),
    ("prose_floor_chars", 200,
     "A segment is a frame candidate only if the assistant wrote at least this many characters in it. Below "
     "it sit lines like 'Conversation compacted' - no problem and outcome fit in less (4% of segments)."),
    ("refine_prose_chars", 2000,
     "How much of a segment's prose (head + tail) the model reads when it REFINES a frame the session itself "
     "marked, instead of drafting one from the full prose."),
    ("checkpoint_trace_bytes", 6_000_000,
     "an OPEN session whose trace has grown by this many bytes since its last checkpoint is framed up to what "
     "it has finished, even if its terminal never signals a compaction. Measured: a compaction comes every ~1,585 "
     "transcript entries, about 6 MB of engram trace."),
)


def settings(root) -> dict[str, int]:
    """The `[frames]` section of `<root>/config.toml`, validated — via `config.section_values`."""
    from engram import config as _config
    return _config.section_values(root, "frames", SETTINGS)


def config_block(values: dict | None = None) -> str:
    """The commented `[frames]` section, via the ONE renderer `config.section_block`."""
    from engram import config as _config
    return _config.section_block("frames", [
        "How session FRAMES are produced. Read by engram's framer; an unknown key here is",
        "warned about, a non-integer value refused."], SETTINGS, values)


def build(root: Path, session_id: str, project: str, llm_fn=None,
          stats: dict | None = None, hold_back_last: bool | None = None,
          deadline: float | None = None) -> list[Path]:
    """Produce every `session-frame` for one session. `[]` is a VALID result."""
    store = Store(root)
    # the session's START, read ONCE — it is fixed for the session's life, which is what
    # keeps every frame's id stable across a re-run.
    from engram.session import start_of as _start_of   # the ONE home for this fact
    _started = _start_of(root, session_id)
    # the shared bounded reader. ⚖️ `read_head` answers `""` on `OSError` where this
    # RAISED. The read sits inside a `next(...)` over a glob, so ONE unreadable page aborted the
    # search for a session whose own page was perfectly readable; skipping it is better.
    page = next((p for p in store.pages_dir.glob("discussion-*.md")
                 if f"session: {session_id}" in _paths.read_head(p, 400)), None)
    if page is None:
        return []                       # no page at all — not evidence about the MATERIAL, and
                                        # `framable()` only yields sessions that have one
    _size = page.stat().st_size
    _hold = hold_back_last
    if _hold is None:
        from engram import session as _session_live
        _hold = session_id in _session_live.live(root)                       # the one rule
    _seen = framed_page_bytes(root, session_id)
    if _seen is not None and _size > _seen:
        _reset_framing_attempts(root, session_id)
    _record_page_bytes(root, session_id, _size)
    # a JOINED page names its conversation's last session, and every frame built over it carries
    # that too — so `existing_for` can tell them from frames an older capture built over the first half alone.
    _through_id = through_in(_paths.read_frontmatter(page))
    _through = f"through: {_through_id}\n" if _through_id else ""
    # the page is parsed as a LINE STREAM and never held whole (810 MB for one 92 MB page).
    from engram.advise import adapters as _adapters
    with page.open(encoding="utf-8") as _fh:
        turns, _marks = parse_page(page_lines(_fh), _adapters.get(None))
    if not turns:
        # ⚖️ COUNTS. A `full` page that parses to zero turns will parse to zero turns forever
        # (empty shells travel as `full`), so this is a permanent entrance to the retry
        # loop — exactly what the cap exists to bound.
        record_framing_attempt(root, session_id, wrote=0, why="no-turns")
        return []

    llm_fn = llm_fn or _default_llm(root)
    if llm_fn is None:
        return []                       # no model ⇒ the job is UNAVAILABLE, not degraded

    from engram import llm as _llm
    from engram import segments as _segments
    from engram.advise import adapters as _adapters
    # each frame names its session's ARC. ⚠️ The arc is no longer SENT to the drafter: the question it
    # was sent for, `open_at_end`, is retired: it was answered yes 76 times of 76. So the page
    # is located, never read here.
    _arc_page = _arc_of(root, project, session_id)
    with _llm.availability_scope() as _endpoint:
        # every discussion page is Claude Code's today; a page from another terminal must name it.
        # every candidate, heaviest first, within this session's share of the daily budget,
        # skipping what an earlier pass already judged. The judged keys and what remains are recorded below.
        _cfg = settings(root)
        from engram import config as _config
        _budget = _config.load(root).llm_tokens_per_day * _cfg["session_budget_share"] // 100
        _judged_before = set(judged_keys(root, session_id))
        report = _segments.run(turns, llm_fn, max_frames=MAX_FRAMES_PER_SESSION,
                               machine=_adapters.get(None).is_machine_turn,
                               budget=_budget, judged=_judged_before, floor=_cfg["prose_floor_chars"],
                               # what the session marked with engram's own tools
                               markers=_marks, refine_cap=_cfg["refine_prose_chars"],
                               hold_back_last=_hold,
                               deadline=deadline)
    record_judged(root, session_id, report["judged"], report["remaining"])
    cov = 1.0
    closed = [{"FRAME": f.get("problem", "")[:60], "PROBLEM": f.get("problem", ""),
               "OUTCOME": f.get("outcome", ""),
               # from the SAME call — the judge pass is absorbed
               "KIND": f.get("kind", ""), "SLOTS": f.get("slots") or {}, "ASK": f.get("ask", ""),
               "RULED_OUT": f.get("ruled_out") or [],
               "ENGRAMS": f.get("engrams") or [],
               # a frame may span a RUN of segments, so its range comes from the draft itself
               "RANGES": f"{f['start']}-{f['end'] - 1}"}
              for f in report["frames"]]
    written: list[Path] = []
    _refused = {"incomplete": 0, "no_ranges": 0, "not_concrete": 0, "too_short": 0}
    for f in closed:
        problem, outcome = f.get("PROBLEM", "").strip(), f.get("OUTCOME", "").strip()
        ranges = parse_ranges(f.get("RANGES", ""), len(turns))
        if not problem or not outcome:
            _refused["incomplete"] += 1
            continue
        if not ranges:
            _refused["no_ranges"] += 1
            continue
        if not concrete(problem):
            _refused["not_concrete"] += 1
            continue
        body_turns = [t for a, b in ranges for t in turns[a:b + 1]]
        body = render_turns(body_turns)
        if len(body) < MIN_FRAME_CHARS:
            _refused["too_short"] += 1
            continue

        name = frame_name(session_id, ranges, problem, project, _started)
        _pending.write_page(
            store.pages_dir / f"{name}.md",
            f"---\nname: {name}\nkind: session-frame\nprojects: [{project}]\n"
            f"session: {session_id}\n{_through}writer: producer\nranges: {ranges}\ncoverage: {cov:.3f}\n"
            f"frame: {f.get('FRAME', '')}\n{_ruled_out_line(f.get('RULED_OUT'))}"
            f"{'arc: ' + _arc_page.stem + chr(10) if _arc_page is not None else ''}---\n"
            f"**Problem:** {problem}\n\n**Outcome:** {outcome}\n\n"
            # Coverage travels ON the page: a frame set built over part of a session must never be
            # indistinguishable from one built over all of it: behaviour at the cap is DECLARED.
            # `ranges:` is the provenance — any frame is re-checkable against its source.
            f"*Assembled from turns {ranges} of session `{session_id}` "
            f"(map coverage {cov:.1%}). Verbatim, original order.*\n\n## Turns\n\n{body}\n", credentials=_pending.WRITER)
        written.append(store.pages_dir / f"{name}.md")

        # 🔑 THE ENGRAM IS WRITTEN HERE, from the SAME call that drafted the frame —
        # through `keep_engram`, the ONE save path `distil` shares.
        keep_engram(root, name, session_id, project,
                    f.get("KIND") or "", f.get("SLOTS") or {}, f.get("ASK") or "")
        # an engram the session SAVED inside this frame's segment names the frame (`also_from`).
        for _saved in f.get("ENGRAMS") or []:
            if (store.pages_dir / f"{_saved}.md").exists():
                link_to_existing(root, _saved, name)

    # 🔑 PUBLISH THE REFUSALS. `stats` is filled rather than returned so the signature stays
    # `list[Path]` for every existing caller, and it is EXPLICIT — no module-level counter a second
    # call would inherit. A caller that does not care passes nothing and behaves exactly as before.
    _total_refused = sum(_refused.values())
    if stats is not None:
        stats.update({f"refused_{k}": v for k, v in _refused.items()})
        stats["produced"] = len(written)
        stats["refused"] = _total_refused
        stats["tokens_spent"] = report.get("tokens_spent", 0)      # what this session REALLY cost
        # What the caller needs to tell a pass that FINISHED from one the cycle's deadline stopped.
        stats["judged"] = len(report.get("judged") or [])
        stats["remaining"] = report.get("remaining", 0)
        stats["deadline_stop"] = bool(report.get("deadline_stop"))
    if _total_refused and not written:
        # ⛔ LOUD, because this is the case that read as absence: every frame this session offered was
        # refused, so it looks exactly like a session with no closed subarc and nothing says otherwise.
        from engram import logs as _logs
        _logs.get("frames").warning(
            "session %s: 0 frames written, %d refused (%s) — the material was produced and did not "
            "pass the ratifiers, which is NOT the same as having nothing to frame",
            session_id[:8], _total_refused,
            ", ".join(f"{k}={v}" for k, v in _refused.items() if v))
    if not written and _endpoint["unavailable"]:
        from engram import logs as _logs
        _logs.get("frames").warning(
            "session %s: 0 frames, NOT counted as an attempt — the endpoint refused %d call(s) "
            "(latest: %s), which says nothing about this session", session_id[:8],
            _endpoint["unavailable"], _endpoint["why"])
        return written
    # a pass that JUDGED candidates and left more for the next pass made progress; it is not an
    # empty attempt, and counting it would retire a long session before it was ever read to the end.
    if report["judged"] and report["remaining"]:
        return written
    n = record_framing_attempt(root, session_id, wrote=len(written), why=_why_no_frame(report, _total_refused))
    if not written and n >= FRAMING_MAX_ATTEMPTS:
        from engram import logs as _logs
        _logs.get("frames").warning(
            "session %s produced no frames on %d attempts — it will no longer be re-queued. This "
            "bounds the loop; it does not judge the material", session_id[:8], n)
    return written


#: A frame body's turn marker — the format `render_turns` writes. One writer, one reader, round-tripped.
_FRAME_TURN = re.compile(r"^\*\*(user|assistant|tool)\*\*\s*$")

RAW_SECTION = {"session-frame": (_paths._TURNS_MARKER, _FRAME_TURN, lambda m: (m.group(1).lower(), "")),
               "discussion": (_paths._TRANSCRIPT_MARKER, _TURN, _role_and_tool)}


def turn_head(kind: str, line: str) -> "tuple[str, str] | None":
    """`(role, tool)` when `line` begins a turn of a `kind` page's raw section, else `None`."""
    _marker, begins, who = RAW_SECTION[kind]
    m = begins.match(line)
    return who(m) if m else None


def _ruled_out_line(items) -> str:
    """`ruled_out: a ;; b` frontmatter. Empty when nothing was ruled out; one line always."""
    items = [" ".join(str(x).split()) for x in (items or []) if str(x).strip()]
    return f"ruled_out: {' ;; '.join(items)}\n" if items else ""


def stamp_metadata(page: Path, key: str, value: str) -> bool:
    """Write ONE frontmatter field on a frame."""
    # the FRONTMATTER is read and rewritten; the body is STREAMED from the old file, never held — this read
    # and rewrote the whole page, 2.6 GB for a 274 MB discussion page. The body is byte-identical by construction.
    with page.open("rb") as fh:
        first = fh.readline()
        if first != b"---\n":
            return False
        front = [first]
        for raw in fh:
            if raw == b"---\n":
                break
            front.append(raw)
        else:
            return False
        body_at = fh.tell() - len(b"---\n")
    head = b"".join(front).decode("utf-8")[:-1]            # as `text[:end]` was: without the newline before `---`
    new_head = stamped_head(head, key, value)
    if new_head is None:
        return False

    def _chunks():
        yield new_head
        with page.open("rb") as src:
            src.seek(body_at - 1)                          # from the newline before `---`: the body is copied as is
            while chunk := src.read(1 << 20):
                yield chunk

    atomic_write_stream(page, _chunks())
    return True


def stamped_head(head: str, key: str, value: str) -> str | None:
    """`head` (a page's text up to its frontmatter's closing `---`, without the newline before it) with ONE
    field set; `None` when it would not change. The one home of the stamp rule — `stamp_metadata` and
    the streamed repairs, which write the stamp INTO the head as they stream, both use it.
    """
    line = f"{key}: {' '.join(str(value).split())}"
    pat = re.compile(rf"^{re.escape(key)}:.*$", re.M)
    new_head = pat.sub(lambda _m: line, head, count=1) if pat.search(head) else head + "\n" + line
    return None if new_head == head else new_head


def unstamp_metadata(page: Path, key: str) -> bool:
    """Remove ONE frontmatter field from a frame — `stamp_metadata`'s inverse. Same contract: the body
    after the edit must be byte-identical, or nothing is written. `False` when the field is not there.
    """
    text = page.read_text(encoding="utf-8")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        return False
    end = text.index("\n---\n", 4)
    head, rest = text[:end], text[end:]
    new_head = re.sub(rf"\n{re.escape(key)}:[^\n]*", "", head, count=1)
    new = new_head + rest
    if new_head == head or new.partition("\n---\n")[2] != text.partition("\n---\n")[2]:
        return False
    atomic_write(page, new)
    return True


def render_turns(turns: list[tuple[str, str]]) -> str:
    """A frame's verbatim turns as its body writes them — the ONE writer `turns_of_frame` inverts."""
    return "\n\n".join(f"**{r}**\n\n{txt}" for r, txt in turns)


def turns_of_frame(page_text: str) -> list[tuple[str, str]]:
    """`(role, text)` per turn of a FRAME's own body — the inverse of `render_turns`."""
    _head, sep, body = (page_text or "").partition("\n## Turns\n")
    if not sep:
        return []
    turns: list[tuple[str, str]] = []
    role, buf = None, []
    for line in body.splitlines():
        m = _FRAME_TURN.match(line)
        if m:
            if role is not None:
                turns.append((role, "\n".join(buf).strip()))
            role, buf = m.group(1), []
        elif role is not None:
            buf.append(line)
    if role is not None:
        turns.append((role, "\n".join(buf).strip()))
    return turns


def linked_engrams(root, frame: str) -> list[str]:
    """Engrams distilled from `frame` — DERIVED from their `source:` and `also_from:`, never stored on the
    frame, which is immutable.
    """
    out = []
    for p in (Path(root) / "pages").glob("*.md"):
        if p.name.startswith(("frame-", "discussion-", "thread-", "arc-", "superarc")):
            continue
        head = _paths.read_head(p, 1200).split("\n---", 1)[0]
        if re.search(rf"^source:\s*{re.escape(frame)}\s*$", head, re.M) or \
                re.search(rf"^also_from:\s*\[.*\b{re.escape(frame)}\b.*\]", head, re.M):
            out.append(p.stem)
    return out


def _why_no_frame(report: dict, refused: int) -> str:
    """The commonest reason a framing pass wrote no frame, as a key of `ATTEMPT_CAUSES`; the one declared
    first wins a tie.
    """
    counts = dict(report.get("nothing") or {})
    if report.get("failed"):
        counts["empty-reply"] = counts.get("empty-reply", 0) + int(report["failed"])
    if refused:
        counts["frames-refused"] = refused
    return max(ATTEMPT_CAUSES, key=lambda c: counts.get(c, 0)) if counts else "no-candidates"


def distil(root, frame_page: Path, project: str, llm_fn=None, said: "dict | None" = None) -> "Path | None":
    """Distil a frame that never got its engram — the SAME draft call `build` makes."""
    from engram import segments as _segments
    said = {} if said is None else said
    said["why"] = ""
    if linked_engrams(root, frame_page.stem):
        return None
    text = frame_page.read_text(encoding="utf-8")
    turns = turns_of_frame(text)
    if not turns:
        said["why"] = "no-turns"
        return None
    llm_fn = llm_fn or _default_llm(root)
    if llm_fn is None:
        return None
    heard: dict = {"reply": None}

    def _listening(prompt, op=""):
        heard["reply"] = llm_fn(prompt, op)
        return heard["reply"]

    d = _segments.draft(turns, _segments.Segment(0, len(turns)), _listening)
    if not d:
        said["why"] = _segments.why_nothing(heard["reply"])
        return None
    said["why"] = "not-saved" if (d.get("kind") or "").strip() else "no-kind"      # read only when nothing is saved
    if d.get("ruled_out"):                         # metadata only — body and name untouched
        stamp_metadata(frame_page, "ruled_out", _ruled_out_line(d["ruled_out"])[len("ruled_out: "):].strip())
    m = re.search(r"^session:\s*(\S+)", text.split("\n---", 1)[0], re.M)
    return keep_engram(root, frame_page.stem, m.group(1) if m else "", project,
                       d.get("kind", ""), d.get("slots") or {}, d.get("ask", ""))


#: The distillation backfill's own tally — the SAME counter framing uses, under its own key:
#: a frame the model keeps answering `none` for leaves the backfill after `FRAMING_MAX_ATTEMPTS`.
DISTIL_ATTEMPTS_KEY = "distil_attempts"


def undistilled(root) -> list[tuple[str, str]]:
    """`(frame, project)` for every frame with NO linked engram, still under its attempt cap."""
    pages = Path(root) / "pages"
    linked: set[str] = set()
    for p in pages.glob("*.md"):
        if p.name.startswith(("frame-", "discussion-", "thread-", "arc-", "superarc")):
            continue
        head = _paths.read_head(p, 1200).split("\n---", 1)[0]
        linked |= set(re.findall(r"^source:\s*(frame-\S+)\s*$", head, re.M))
        m = re.search(r"^also_from:\s*\[(.*)\]", head, re.M)
        if m:
            linked |= {x.strip() for x in m.group(1).split(",") if x.strip()}
    out = []
    for p in sorted(pages.glob("frame-*.md")):
        if p.stem in linked or framing_attempts(root, p.stem, key=DISTIL_ATTEMPTS_KEY) >= FRAMING_MAX_ATTEMPTS:
            continue
        m = re.search(r"^projects:\s*\[([^\],]*)", _paths.read_head(p, 600), re.M)
        out.append((p.stem, (m.group(1).strip() if m else "")))
    return out


def keep_engram(root, name: str, session: str, project: str, kind: str, slots: dict,
                ask: str = "") -> "Path | None":
    """Save the engram distilled with frame `name` — the ONE save path `build` and `distil` share."""
    from engram import schema as _schema
    _kind, _slots = (kind or "").strip().lower(), (slots or {})
    # 🚨 a MODEL may never mint a `secret`, however well-formed its proposal.
    # `secret` is in `authorable()`, so this gate alone would let a judge create one — the exact
    # hole `_NEVER_DISTILLED` guarded in the deleted distiller.
    if _kind in _schema.NEVER_MODEL_MINTED:
        _kind = ""
    if _kind and _kind not in _schema.distillable():
        # 🔇 this was a SILENT drop — a reply naming `frame` (retired) lost the
        # engram with no trace, and 230 of 794 frames kept one. Named now, the kind and the frame.
        from engram import logs as _logs
        _logs.swallowed("frames", f"frame {name}: the drafter named kind {_kind!r}, which schema "
                        f"will not let a frame write — no engram", None, advisory=True)
        _kind = ""
    if _kind and _kind in _schema.distillable() and not _schema.missing_slots(_kind, _slots):
        try:
            from engram import authoring as _authoring, context as _ctx
            return _authoring.save_typed(root, _kind, _slots, project=project,
                                         context=ask, context_src=_ctx.SRC_SEED,
                                         session=session or None, writer="producer",
                                         extra={"source": name})
        except _authoring.DuplicatePage as dup:
            # A DUPLICATE IS A LINK, NOT A LOSS. The knowledge already
            # exists; this frame is evidence that another session hit it too — the strongest thread
            # evidence there is. It was caught and only logged (21 in one day), dropping both edges.
            link_to_existing(root, dup.existing, name, ask)
            return Path(root) / "pages" / f"{dup.existing}.md"
        except Exception as exc:              # noqa: BLE001 — logged, and the frame still stands
            from engram import logs as _logs
            _logs.swallowed("frames", "saving the engram distilled with the frame", exc)
    return None


def link_to_existing(root, existing: str, frame: str, ask: str = "") -> bool:
    """Link `frame` to the EXISTING page that already holds its knowledge."""
    from engram import context as _ctx
    page = Path(root) / "pages" / f"{existing}.md"
    if not page.exists():
        return False
    text = page.read_text(encoding="utf-8")
    head, sep, body = text.partition("\n---")
    if not sep:
        return False
    m = re.search(r"^also_from:\s*\[(.*)\]\s*$", head, re.M)
    have = [x.strip() for x in (m.group(1).split(",") if m else []) if x.strip()]
    linked = frame not in have
    if linked:
        line = f"also_from: [{', '.join(have + [frame])}]"
        head = (head[:m.start()] + line + head[m.end():]) if m else head + "\n" + line
        _pending.write_page(page, head + sep + body, credentials=_pending.WRITER)
    if ask.strip():
        _ctx.remember(root, ask, [existing], src=_ctx.SRC_SEED)
    return linked


def through_in(page_text: str) -> str:
    """The `through:` a JOINED discussion page names — its conversation's last session. `""` if none."""
    import re
    m = re.search(r"^through:\s*(\S+)", page_text.split("\n---", 1)[0], re.M)
    return m.group(1) if m else ""


def through_of(store: Store, session_id: str) -> str:
    """`through_in` for the discussion page stamped `session: <session_id>`, reading each page's HEAD only."""
    # `_paths` is imported at MODULE level now — one home for the import, not one per
    # function. `paths` imports only `os` and `pathlib`, so the edge cannot make a cycle.
    for p in store.pages_dir.glob("discussion-*.md"):
        head = _paths.read_head(p)
        if f"session: {session_id}\n" in head:
            return through_in(head)
    return ""


def existing_for(store: Store, session_id: str, through: str = "") -> list[Path]:
    """Frames already written for this session — the idempotence guard on a re-drain."""
    return [p for p in store.pages_dir.glob("frame-*.md")
            if f"session: {session_id}\n" in (head := _paths.read_head(p, 400))
            and (not through or f"through: {through}\n" in head)]


#: THE JUDGE: one `frame-candidate` becomes a typed canonical engram, or
#: nothing. The precedent is exact: `command-candidate` already turns an observed trajectory into a
#: `command` engram on a background lane, and the ratifier is `schema.missing_slots()`.
JUDGE = """You are deciding whether one closed piece of work is worth keeping as a REUSABLE engram.

Below is a frame from a real session: a problem, what closed it, and the turns it happened in.

Choose ONE kind, and supply EVERY slot that kind requires:

  gotcha  -> trap, tell, fix        (a trap that looks fine; how you notice; what resolves it)
  fix     -> symptom, cause, fix    (something broke; the root cause; what fixed it)
  command -> intent, run            (what you want done; the exact command)
  infra   -> ask, answer            (a question about this setup; the answer)
  frame   -> frame, prevents, tell  (how to reason about a class of problem)
  none    -> supply no slots

Output EXACTLY:

KIND: <one of the above>
SLOTS: <slot>=<text> ;; <slot>=<text> ;; ...
ASK: <the question a future session would ASK to reach this knowledge — or NONE>

🚨 KIND: none is the RIGHT answer whenever this frame does not genuinely carry that kind's slots.
A wrong kind with invented slots is worse than no page at all — it will be OFFERED to someone
mid-task, and an invented `fix:` is read by someone mid-incident. Do not stretch an observation into
a `frame`, and do not invent a `fix` for a trap whose resolution this session never found.

An UNRESOLVED frame almost never earns a kind: nothing closed, so there is no `fix` and no `answer`.
Say KIND: none.

`ASK:` is the QUESTION A FUTURE SESSION WOULD ASK to reach this knowledge — **write it yourself, in
clear words**, drawing on the WHOLE segment including your own reasoning. Do not quote the user: the
knowledge in a session lives in the assistant's analysis, while the user's turns are instructions.
Measured on 8 real frames, restricting this to the user's wording produced an ask on only **2**, and
the frame carrying the single best engram named NONE — so the supply was thin AND uncorrelated with
value.

It becomes a CONTEXT EDGE, so phrase it the way someone would actually type it while ABOUT TO HIT this
problem (a correct page can share **0 of 6 tokens** with the question that needs it). The
node is filed as a SEED, which records honestly that it was generated rather than observed — so
generating is expected here; only mislabelling would be dishonest. Still answer `ASK: NONE` when the
segment settled nothing worth reaching for.

Write each slot so it is useful to someone who was NOT in this session: name the real symbols, paths,
identifiers and numbers rather than referring to "the issue" or "the change".

--- FRAME ---
{frame}
--- END ---"""


def parse_judgement(raw: str) -> tuple[str, dict, str]:
    """`KIND:` + `SLOTS:` + `ASK:` → `(kind, slots, ask)`. Unparseable is `("", {}, "")` — no kind."""
    kind, slots, ask = "", {}, ""
    for line in (raw or "").splitlines():
        s = re.sub(r"^\s*[-*]\s*", "", line).replace("**", "").strip()
        if s.upper().startswith("KIND:"):
            kind = s[5:].strip().lower()
        elif s.upper().startswith("SLOTS:"):
            for part in s[6:].split(";;"):
                key, _, val = part.partition("=")
                if key.strip() and val.strip():
                    slots[key.strip().lower()] = val.strip()
        elif s.upper().startswith("ASK:"):
            cand = s[4:].strip()
            ask = "" if cand.upper().startswith("NONE") else cand
    return kind, slots, ask


def judge_frame(root: Path, frame_page: Path, project: str, llm_fn=None, stats: dict | None = None) -> Path | None:
    """One frame → a typed canonical engram, or `None`."""
    from engram import authoring, llm as _llm, schema

    llm_fn = llm_fn or _default_llm(root)
    if llm_fn is None:
        return None                                  # no model ⇒ UNAVAILABLE, never a degraded engram

    text = frame_page.read_text(encoding="utf-8")
    with _llm.availability_scope() as _asked:
        reply = llm_fn(JUDGE.format(frame=text[:20_000]), "judge") or ""
    if not reply.strip() and _asked["unavailable"]:
        # the call was NOT SENT or the endpoint refused it. Nothing was learned about this frame: it waits,
        # said as a warning with who refused. At ERROR, eight waiting frames wrote 248 errors in a day of a used-up quota.
        from engram import logs as _logs
        _logs.swallowed("frames", f"judging {frame_page.stem} — the model could not be asked ({_asked['why']}), "
                                  f"so this frame waits for it", None, advisory=True)
        if stats is not None:
            stats["failed"] = True                   # not a verdict: the record stays, and the lane charges no attempt
        return None
    if not reply.strip():
        from engram import logs as _logs
        _logs.swallowed("frames", f"judging {frame_page.stem} — the model returned nothing, so this "
                                  f"frame yields no typed engram (this is NOT the frame earning "
                                  f"none; that answer is `KIND: none`)", None, advisory=False)
        if stats is not None:
            stats["failed"] = True                   # the caller must not record this as a verdict
        return None
    kind, slots, ask = parse_judgement(reply)
    if not kind or kind not in schema.authorable() or schema.missing_slots(kind, slots):
        return None                                  # the escape, and it must stay reachable
    try:
        from engram import context as _ctx
        _sess = ""
        _m = _re.search(r"^session:\s*(.+?)\s*$", _paths.read_head(frame_page, 600), _re.M)
        if _m:
            _sess = _m.group(1).strip()
        page = authoring.save_typed(root, kind, slots, project=project, context=ask,
                                    context_src=_ctx.SRC_SEED,   # GENERATED, and says so
                                    session=_sess or None, writer="producer")
    except Exception as exc:  # noqa: BLE001 — a duplicate is a real answer
        from engram import logs as _logs
        _logs.swallowed("frames", "saving the engram distilled from a frame", exc)
        return None
    # `source:` records WHICH frame this came from, so the engram is answerable to its evidence and
    # the frame's "engrams distilled from me" list is DERIVED at read time rather
    # than stored on the frame — which would make an immutable page mutable.
    body = page.read_text(encoding="utf-8")
    atomic_write(page, body.replace("\n---\n", f"\nsource: {frame_page.stem}\n---\n", 1))
    return page


# ── A FRAME WIDER THAN A SEGMENT MAY BE IS RETIRED — only if nothing needs it ─────────────────────────

#: Where a retired frame goes. Outside `Store._INDEX_INPUT_DIRS`, so the index drops it on its next rebuild by
#: construction (the index is keyed on its inputs' identity), and outside `pages/`, so no reader sees it. MOVED, never
#: deleted: a frame someone turns out to need is moved back.
RETIRED_DIR = "retired"


def keep_in_retired(root, src: Path) -> Path:
    """Move `src` to `retired/` under its own file name, bytes unchanged, and say where it is. The ONE way
    a page gets there. `retired/<name>.md` is always the page that left LAST under that name: an older
    copy kept there with other bytes is first moved beside it, under its own content hash. So nothing is
    written over, and bringing a name back brings back what left last.
    """
    import hashlib
    gone = Path(root) / RETIRED_DIR / src.name
    gone.parent.mkdir(parents=True, exist_ok=True)
    if gone.exists() and (older := gone.read_bytes()) != src.read_bytes():
        _portable_rename.replace(gone, gone.with_name(f"{src.stem}.{hashlib.sha256(older).hexdigest()[:8]}{src.suffix}"))   # move-ok: kept beside
    _portable_rename.replace(src, gone)   # move-ok: retired, never deleted
    return gone

_FRAME_REF = re.compile(r"frame-[A-Za-z0-9_-]+")


def retire_over_bound(root, *, apply: bool = False) -> list[str]:
    """Frames wider than `segments.MAX_SEGMENT_TURNS`, referenced by nothing, whose session keeps another
    frame.
    """
    import os
    from engram import segments as _segments
    store = Store(root)
    wide: dict[str, Path] = {}
    for p in store.pages_dir.glob("frame-*.md"):
        m = re.search(r"^ranges:.*$", _paths.read_head(p, 800).split("\n---", 1)[0], re.M)
        width = sum(int(b) - int(a) + 1 for a, b in re.findall(r"\((\d+),\s*(\d+)\)", m.group(0))) if m else 0
        if width > _segments.MAX_SEGMENT_TURNS:
            wide[p.stem] = p
    if not wide:
        return []
    referenced: set[str] = set()
    for p in store.pages_dir.glob("*.md"):
        if p.name.startswith(("discussion-", "frame-")):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        head, _sep, body = text.partition("\n---\n")
        referenced.update(n for n in _FRAME_REF.findall(head) if n in wide)
        referenced.update(n for n in re.findall(r"\[\[(frame-[^\]|#]+)", body) if n in wide)
    out: list[str] = []
    for name, p in sorted(wide.items()):
        if name in referenced:
            continue
        sid = (re.search(r"^session:\s*(\S+)", _paths.read_head(p, 800), re.M) or [None, ""])[1]
        others = [f for f in existing_for(store, sid, through=through_of(store, sid)) if f.stem != name] if sid else []
        if not others:
            continue
        out.append(name)
        if apply:
            keep_in_retired(root, p)
    return out

