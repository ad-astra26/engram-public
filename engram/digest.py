"""Discussion digest — extract a session transcript into a `discussion` page."""
from __future__ import annotations

from engram import portable as _portable_rename

from engram import naming
from engram.naming import slug

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from engram import paths as _paths
from engram.chain import Chain, content_hash
from engram.store import Store
from engram.paths import atomic_write, partial_path
from engram import store as _store_mod
from itertools import chain as _chain
from engram import pending as _pending


_WIKILINK = re.compile(r"\[\[([^\]]+)\]\]")


def _defang(text: str) -> str:
    """Transcript/LLM output is UNTRUSTED (a digest is sealed `inferred` and autosearched into every future
    session, cross-project). Defang wikilinks — `[[x]]` → `⟦x⟧` — so a smuggled link can never become a
    LIVE link the store graph and session-start treat as real. Also collapse any run of backticks so
    fenced content below cannot be broken out of.
    """
    text = _WIKILINK.sub(lambda m: f"⟦{m.group(1)}⟧", text)
    return re.sub(r"`{2,}", "`", text)


def _quote(text: str) -> str:
    """Fence untrusted content as a Markdown blockquote — every line prefixed `>` — so a directive in a
    transcript reads as QUOTED DATA, never a bare instruction to the agent that later reads the page.
    Blockquotes have no closing delimiter, so (unlike a code fence) the content cannot escape the quote.
    """
    return "\n".join(f"> {ln}" if ln else ">" for ln in text.splitlines()) or ">"


_TOOL_OUT_CHARS = 800


def _text(content) -> str:
    """Plain text out of whatever a caller hands us. **No vendor block walking** — that moved to
    `TerminalAdapter.import_transcript`, so this is now only the trivial coercion the remaining callers
    need.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x for x in content if isinstance(x, str)).strip()
    return ""

def _is_wrapper(text: str) -> bool:
    """A harness-generated user line, not a real prompt: any `<…>` wrapper (`<local-command-caveat>`,
    `<command-name>`, `<local-command-stdout>`), or whatever the terminal's adapter calls a machine turn
    — a bare slash command (`/resume`, `/compact`), a caveat banner, hook feedback.
    """
    from engram.advise import adapters as _adapters
    s = text.strip()
    return (not s) or s.startswith("<") or _adapters.get(None).is_machine_turn(s)


def _outline(messages: list[tuple[str, str]]) -> str:
    """Deterministic distillation: the user's questions frame the discussion; assistant leads follow."""
    lines: list[str] = []
    for role, text in messages:
        if role == "user":
            lines.append(f"- **Q:** {text.strip().splitlines()[0][:200]}")
        elif role == "assistant" and lines:
            lines.append(f"  - {text.strip().splitlines()[0][:200]}")
    return "\n".join(lines)


#: Kinds a DISTILLER may never produce, however well-formed its proposal. `secret` is written only
#: by a human through `authoring.save_typed`, which seals the value; anything reaching
#: `pages_dir` by another route would be plaintext.
_NEVER_DISTILLED = frozenset({"secret"})

#: A bullet shorter than this is a fragment ("- done", "- fixed the test"), and a page costs an index
#: row on the hot path forever. The floor keeps the promotion honest rather than prolific.
_MIN_SALIENT_CHARS = 40

#: …and an upper bound: past this a "fact" is a paragraph, which is the grain problem again, smaller.
_MAX_SALIENT_CHARS = 300

#: The most facts one session may leave. Matches what `llm.distill` is asked for (4-8 bullets), so
#: both rungs of the ladder cost the index the same.
_MAX_SALIENT = 8

_STATES_SOMETHING = re.compile(
    r"(?i)\b(we (decided|chose|picked|agreed|settled)|decided to|the root cause|root cause is|"
    r"turns out|the fix (is|was)|the reason (is|was)|worth remembering|the trap|"
    r"must (be|never|always)|it never |cannot |because )")

_IS_NARRATION = re.compile(
    r"(?i)^(let me|let'?s|lets|i'?ll|i will|i'?m going to|now i|next[,.]? |first[,.]? |"
    r"i need to|i should|going to|running |reading |checking |looking )")

#: A request is not a finding. User prompts carry plenty of "rather than" and "instead of".
_IS_REQUEST = re.compile(r"(?i)^(and )?(please|can you|could you|lets please|let'?s please|thank)")

_HAS_REQUEST_MARKER = re.compile(r"(?i)\b(please|thank you|thanks)\b")

_HAS_INTENT_MARKER = re.compile(r"(?i)\b(let me|let[’'´`]?s)\b")

_NON_ANSWER = re.compile(
    r"(?i)(i (don'?t|do not) have|please paste|i need the actual|i'?m unable to|"
    r"no (content|transcript|conversation)|cannot (distill|summari|provide)|"
    r"there is (no|nothing) (content|transcript|to))")


def _salient_sentences(messages: list[tuple[str, str]]) -> str:
    """The sentences a session ASSERTS, so a page can be named for what it was ABOUT."""
    salient: dict[str, str] = {}
    for _role, text in messages:
        _add_salient(text, salient)
    return _salient_lines(salient)


def _add_salient(text: str, salient: dict[str, str]) -> None:
    """Add the sentences `text` asserts to `salient` (`{key: sentence}`, in order), up to `_MAX_SALIENT`:
    the one step `_salient_sentences` takes for each message, so a render that is fed one turn at a time
    takes the same.
    """
    if len(salient) >= _MAX_SALIENT:
        return
    for sentence in re.split(r"(?<=[.!?])\s+", text.replace("\n", " ")):
        s = " ".join(sentence.split())
        if not (_MIN_SALIENT_CHARS <= len(s) <= _MAX_SALIENT_CHARS) or s.endswith("?"):
            continue
        if s[:1] in "-*>|#" or not s[:1].isalpha() or len(s.split()) < 6:
            continue                           # a list/table fragment, not a sentence that stands alone
        if (_IS_NARRATION.match(s) or _IS_REQUEST.match(s)
                or _HAS_REQUEST_MARKER.search(s) or _HAS_INTENT_MARKER.search(s)):
            continue
        if not _STATES_SOMETHING.search(s):
            continue
        salient.setdefault(re.sub(r"[^a-z0-9]+", "", s.lower())[:80], s)
        if len(salient) >= _MAX_SALIENT:
            return


def _salient_lines(salient: dict[str, str]) -> str:
    return "\n".join(f"- {f}" for f in salient.values())


def _bullets(summary: str) -> list[str]:
    """Split the distiller's output into the facts it was asked for."""
    out: list[str] = []
    for line in summary.splitlines():
        stripped = line.strip()
        if stripped[:2] in ("- ", "* ") or stripped.startswith("• "):
            out.append(stripped[2:].strip())
        elif stripped and out:
            out[-1] += " " + stripped
    return [b for b in out if len(b) >= _MIN_SALIENT_CHARS]


def _page_title(summary: str, opening: str) -> str:
    """What the session CONCLUDED, falling back to how it opened."""
    for block in _blocks(summary):
        claim = (block.get("claim") or "").strip()
        if claim:
            return claim.rstrip(".")[:70]
    # No distillation. Prefer the opening only if it actually says something.
    return "discussion" if naming.is_filler(opening) else (opening or "discussion")


def _blocks(summary: str) -> list[dict]:
    """Parse `FACT:/WHY:/REF:` blocks. Falls back to bullets, because rung 2 emits those and one input
    shape for promotion is the point (a special case per rung is how they drift).
    """
    blocks: list[dict] = []
    current: dict = {}
    for raw in summary.splitlines():
        line = raw.strip().lstrip("-*• ").strip()
        low = line.lower()
        if low.startswith("fact:"):
            if current.get("claim"):
                blocks.append(current)
            current = {"claim": line[5:].strip()}
        elif low.startswith("why:") and current:
            current["why"] = line[4:].strip()
        elif low.startswith("ref:") and current:
            ref = line[4:].strip()
            current["ref"] = "" if ref.upper() in ("NONE", "N/A", "") else ref
        elif low.startswith("kind:") and current:
            kind = line[5:].strip().lower()
            current["kind"] = "" if kind in ("none", "n/a", "") else kind
        elif low.startswith("slots:") and current:
            # `<slot>=<text> ;; <slot>=<text>` — `;;` because a slot's text is prose and will contain
            # commas and semicolons, but never a doubled one.
            slots: dict[str, str] = {}
            for part in line[6:].split(";;"):
                key, _, val = part.partition("=")
                if key.strip() and val.strip():
                    slots[key.strip().lower()] = val.strip()
            current["slots"] = slots
    if current.get("claim"):
        blocks.append(current)
    if blocks:
        return [b for b in blocks if len(b["claim"]) >= _MIN_SALIENT_CHARS]
    return [{"claim": b} for b in _bullets(summary)]        # rung 2's shape


#: The frontmatter line a CHECKPOINT render carries. ONE home: `render_session_page` writes it and
#: `captured_sessions` reads it.
CHECKPOINT_STAMP = "rendered: checkpoint"


def captured_sessions(store) -> set[str]:
    """The sessions whose knowledge IS on a page — the ONE home of *captured*."""
    import re
    from engram import paths as _paths
    out: set[str] = set()
    for f in store.pages_dir.glob("discussion-*.md"):
        head = _paths.read_frontmatter(f)
        m = re.search(r"^session:\s*(\S+)", head, re.M)
        if m and not re.search(rf"^{re.escape(CHECKPOINT_STAMP)}\s*$", head, re.M):
            out.add(m.group(1))
    return out


def page_from_trace(root: Path, session_id: str, project: str,
                    *, route: str, checkpoint: bool = False) -> Path | None:
    """THE SESSION, VERBATIM, as a `discussion` page. `None` when nothing was recorded."""
    from engram import session as _session, trace as _trace
    from engram.chain import Chain
    from engram.store import Store
    store = Store(root)
    members = _session.chain_of(Chain(store.chain_path("session")), session_id)
    named, through = members[0], (members[-1] if len(members) > 1 else "")
    # A CHECKPOINT APPENDS WHAT WAS ADDED when the conversation is one session and its last checkpoint's
    # state still describes the page; anything else renders in full. Only a checkpoint of ONE session keeps state.
    keeps_state = checkpoint and len(members) == 1
    page, facts, end = _append_checkpoint(root, store, named, project, route) if keeps_state else (None, None, None)
    if page is None:
        # the record goes BY, one row at a time. A read that fails is a failed page, never a page of what was
        # read so far: its caller deletes the record of a page that was written.
        with _spool(store) as spool:
            turns = _Turns(spool)
            if keeps_state:
                end = _trace.each_from(named, 0, turns.feed)
                if end is None:
                    raise OSError(f"the record of session {named[:8]} could not be read to its end")
            else:
                for m in members:
                    for row in _trace.rows(m, strict=True):
                        turns.feed(row)
            # the caller states the ROUTE it took — the one fact it knows — and the fidelity is
            # DERIVED from that plus the turns. Neither is defaulted, so no page can claim provenance by
            # omission.
            facts = {}
            page = _render_page(store, named, project, turns, fidelity=_fidelity_of(turns.roles, route=route),
                                through=through, checkpoint=checkpoint, facts=facts)
    if keeps_state and page is not None and end is not None:
        _save_render_state(named, facts, end)
    else:
        # a final render, a joined conversation, nothing rendered: no checkpoint state describes this page any more
        _trace.render_state_path_for(named).unlink(missing_ok=True)
    if page is not None:
        for _m in members:
            Chain(store.log_path).append("session-digest", page.stem, _m)
        try:
            from engram import frames as _frames, frames_gate as _gate
            if not checkpoint and _frames.needs_framing(root, store, named, through=through, page=page):
                _gate.queue_session(root, named, project,
                                    problem=f"session {named[:8]} digested; frames not built yet")
        except Exception as exc:                  # noqa: BLE001 — a page must not be lost to framing
            from engram import logs as _logs
            _logs.swallowed("frames", f"queueing frames for {named[:8]}", exc)
    return page


#: How a page's turns reached us. The caller states this because it is the one fact the caller
#: genuinely KNOWS; everything else about fidelity is derived from the events.
ROUTES = ("capture", "import")


def _fidelity_of(roles: "set[str]", *, route: str) -> str:
    """The provenance of a record whose turns have these `roles`, DERIVED — never defaulted, never assumed."""
    if route not in ROUTES:
        raise ValueError(f"route must be one of {ROUTES}, got {route!r}")
    from engram import trace as _trace
    if not roles:
        return "empty"                     # name the miss, never claim a level
    if route == "capture":
        return "live"
    return "full" if _trace.TOOL in roles else "prose-only"


FIDELITY = ("live", "full", "prose-only", "empty", "prompts-only")    # rebuilt from the prompt log alone


def render_session_page(root: Path, session_id: str, project: str,
                        events, *, fidelity: str, start: str = "") -> Path | None:
    """Render turns to the ONE `discussion` page shape. `None` when there is nothing to render."""
    store = Store(root)
    with _spool(store) as spool:
        turns = _Turns(spool)
        for e in events:
            turns.feed(e)
        return _render_page(store, session_id, project, turns, fidelity=fidelity, start=start)


def _spool(store: Store):
    """Where a render's turns wait for the header, which counts them: a private file with no name, in the
    store's own folder (never the system's temporary one, which may be memory), gone when it is closed
    or its process ends.
    """
    import tempfile
    store.root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryFile(dir=store.root)


class _Turns:
    """A record on its way into a page, fed ONE row at a time: what the header needs is kept, each TURN is
    rendered and redacted ALONE and goes to `spool`. The full render, a joined conversation and the
    checkpoint append all feed this, so no render holds a record and no two renders can differ.
    """

    def __init__(self, spool) -> None:
        self._spool = spool
        self.events = 0                        # every row, turn or not: what the header counts
        self.roles: set[str] = set()           # which kinds of turn it held
        self.opening: str | None = None        # the first line of the first real user turn
        self.salient: dict[str, str] = {}      # at most `_MAX_SALIENT` sentences
        self.redactions = 0
        self.redacted_kinds: set[str] = set()

    def feed(self, e: dict) -> None:
        from engram import secrets as _secrets
        from engram import trace as _trace      # the ONE home of the turn vocabulary
        self.events += 1
        if e.get("event", "") not in _trace.TURNS:
            return
        text = (e.get("payload") or {}).get("text", "")
        if text and e["event"] != _trace.TOOL:
            text = _secrets.redact(text)[0]    # before a line of it is cut: what is left of a cut key no rule knows again
            if self.opening is None and e["event"] == _trace.USER and not _is_wrapper(text):
                self.opening = text.splitlines()[0][:70]
            _add_salient(text, self.salient)
        block, f = _secrets.redact("\n".join(_render_turn(e)))
        self._spool.write((b"\n" if self.roles else b"") + block.encode("utf-8"))
        self.roles.add(e["event"])
        self.redactions += len(f)
        self.redacted_kinds |= {x.kind for x in f}

    def chunks(self):
        """The rendered turns, joined as the page holds them, a block at a time."""
        self._spool.seek(0)
        while chunk := self._spool.read(_COPY_CHUNK):
            yield chunk


def _render_page(store: Store, session_id: str, project: str, turns: _Turns, *, fidelity: str, through: str = "",
                 checkpoint: bool = False, facts: dict | None = None, start: str = "") -> Path | None:
    """The FULL render of a record that has gone by. `None` when it held no row. `facts`, when given, is
    filled with what a checkpoint keeps so the next one can append.
    """
    if not turns.events:
        return None
    if fidelity not in FIDELITY:
        raise ValueError(f"fidelity must be one of {FIDELITY}, got {fidelity!r}")

    store.pages_dir.mkdir(parents=True, exist_ok=True)

    opening = "session" if turns.opening is None else turns.opening
    salient = _salient_lines(turns.salient)
    title = _defang(_page_title(salient, opening))
    # The index row gets the WHOLE extracted claim; the name gets it truncated to stay a usable slug.
    lede = _defang(next((b["claim"] for b in _blocks(salient) if b.get("claim")), "") or opening)
    from engram import ids as _ids
    from engram.session import start_of as _start_of
    # a session the chain never knew (rebuilt from the prompt log) is named by its OWN first prompt's time.
    name = _ids.page_id("discussion", project, start or _start_of(store.root, session_id), session_id)

    salient_ok = any((b.get("claim") or "").strip() for b in _blocks(salient))
    facts = facts if facts is not None else {}
    facts.update({"title": title, "lede": lede, "salient": salient_ok, "events": turns.events, "fidelity": fidelity,
                  "turn_redactions": turns.redactions, "turn_kinds": sorted(turns.redacted_kinds), "page": name})
    return _write_session_page(store, facts, project=project, session_id=session_id, through=through,
                               checkpoint=checkpoint, turns=turns.chunks())


def _header(title: str, lede: str, project: str, session_id: str, n_events: int) -> str:
    """The page body up to its first turn — ONE spelling for the full render and the checkpoint append."""
    return (
        f"# Session — {title}\n\n"
        f"{lede}\n\n"
        f"A `{project}` session, recorded VERBATIM from the hooks: every turn, every tool "
        f"call and every result, in order. This page is the RAW MATERIAL that the session-frame "
        f"producer reads — it is a record of what was said, not a summary of it.\n\n"
        f"**{n_events}** recorded events · session `{session_id}`\n\n"
        f"{_paths._TRANSCRIPT_MARKER}\n\n"          # the line `frames.RAW_SECTION` finds the raw part by
    )


def _write_session_page(store: Store, facts: dict, *, project: str, session_id: str, through: str,
                        checkpoint: bool, turns) -> Path:
    """Compose and write a `discussion` page from its facts and its (already redacted) turn chunks — the
    ONE composer, so a full render and a checkpoint append cannot differ in shape. Streams: `turns` is
    an iterable of `str`/`bytes` chunks that is never joined here. Records in `facts` where the turns
    begin and the page's size.
    """
    from engram import secrets as _secrets
    header, hf = _secrets.redact(_header(facts["title"], facts["lede"], project, session_id, facts["events"]))
    n = len(hf) + facts["turn_redactions"]
    kinds = sorted({f.kind for f in hf} | set(facts["turn_kinds"]))
    note = (f"\n> 🔒 **{n} credential-shaped value(s) REDACTED** before this page was "
            f"written ({', '.join(kinds)}). A silent redaction is an "
            f"unexplained hole — a later reader could not tell it from a session that never said it."
            f"\n") if n else ""
    # The same honesty, for the other kind of hole. The frame passes read the page BODY, not the
    # frontmatter, so a page missing its tool record must say so where the reader actually looks —
    # otherwise "no tools were used" and "the tools are gone" are the same sentence.
    incomplete = {
        "prose-only": ("\n> ⚠️ **PROSE ONLY — this session's tool calls and results are NOT in this "
                       "record.** Migrated from a vendor transcript that no longer carried them. Absence "
                       "of a tool here is not evidence that none was run.\n"),
        # one side of the conversation only, and the page says so where a reader looks.
        "prompts-only": ("\n> ⚠️ **PROMPTS ONLY — rebuilt from Claude's prompt history; the replies, tool "
                         "calls and results are NOT in this record.** Read it as what was asked, never as the "
                         "conversation.\n"),
    }.get(facts["fidelity"], "")
    name = facts["page"]
    page = store.pages_dir / f"{name}.md"
    # `through:` — the conversation's LAST session, written only when the page joins a chain, so
    # framing can tell frames built over half of it from frames built over all of it.
    _through = f"through: {through}\n" if through else ""
    # a page rendered at a CHECKPOINT says so. A render at the session's end writes no such line, so every
    # page written before this claim reads as a final render, which is what it is. `captured_sessions` is the reader.
    _rendered = f"{CHECKPOINT_STAMP}\n" if checkpoint else ""
    prefix = (f"---\nname: {name}\nkind: discussion\nprojects: [{project}]\n"
              f"session: {session_id}\n{_rendered}{_through}fidelity: {facts['fidelity']}\nwriter: producer\n"
              f"digested: {date.today().isoformat()}\n---\n{note}{incomplete}{header}")
    _pending.write_page(page, _chain([prefix], turns), credentials=_pending.WRITER)
    facts["turns_at"] = len(prefix.encode("utf-8"))
    facts["page_bytes"] = page.stat().st_size
    return page


#: How much of the old page a checkpoint append copies per read — the page is never held whole.
_COPY_CHUNK = 1 << 20


def _append_checkpoint(root: Path, store: Store, session_id: str, project: str,
                       route: str) -> "tuple[Path | None, dict | None, int | None]":
    """A checkpoint that APPENDS: the trace read from where the last render stopped, the new turns
    redacted, and the page rewritten by streaming its old turns through. `(page, facts, end)`, or
    `(None, None, None)` when anything does not fit, and the caller renders in full.
    """
    import json as _json
    from engram import ids as _ids
    from engram import trace as _trace
    from engram.session import start_of as _start_of
    _none = (None, None, None)
    if route != "capture":
        return _none
    try:
        st = _json.loads(_trace.render_state_path_for(session_id).read_text(encoding="utf-8"))
        through, at, size = int(st["through"]), int(st["turns_at"]), int(st["page_bytes"])
        facts = {"title": str(st["title"]), "lede": str(st["lede"]), "salient": st["salient"] is True,
                 "events": int(st["events"]), "fidelity": str(st["fidelity"]),
                 "turn_redactions": int(st["turn_redactions"]), "turn_kinds": [str(k) for k in st["turn_kinds"]],
                 "page": str(st["page"])}
    except (OSError, ValueError, KeyError, TypeError):
        return _none                           # silent-ok: no state, or one we cannot trust — render in full
    if not facts["salient"] or facts["fidelity"] != "live":
        return _none
    if facts["page"] != _ids.page_id("discussion", project, _start_of(root, session_id), session_id):
        return _none
    page = store.pages_dir / f"{facts['page']}.md"
    try:
        if page.stat().st_size != size or not 0 < at <= size:
            return _none
    except OSError:
        return _none                           # silent-ok: the page is gone — render in full

    def _old_turns():
        left = size - at
        with page.open("rb") as fh:
            fh.seek(at)
            while left > 0:
                chunk = fh.read(min(_COPY_CHUNK, left))
                if not chunk:
                    raise ValueError("the page shrank while its turns were being copied")
                left -= len(chunk)
                yield chunk
    try:
        with _spool(store) as spool:
            new = _Turns(spool)
            end = _trace.each_from(session_id, through, new.feed)
            if end is None:
                return _none
            facts["events"] += new.events
            facts["turn_redactions"] += new.redactions
            facts["turn_kinds"] = sorted(set(facts["turn_kinds"]) | new.redacted_kinds)
            tail = _chain([b"\n"], new.chunks()) if new.roles else ()
            written = _write_session_page(store, facts, project=project, session_id=session_id, through="",
                                          checkpoint=True, turns=_chain(_old_turns(), tail))
    except (OSError, ValueError) as exc:       # the write aside was dropped; the old page is untouched
        from engram import logs as _logs
        _logs.swallowed("digest", f"appending a checkpoint to {facts['page']}", exc, advisory=True)
        return _none
    return written, facts, end


def _save_render_state(session_id: str, facts: dict, end: int) -> None:
    """Keep what this checkpoint render read and wrote, beside the trace's other cursors."""
    import json as _json
    from engram import trace as _trace
    path = _trace.render_state_path_for(session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _paths.atomic_write(path, _json.dumps({**facts, "through": end}), private=True)
    except OSError as exc:                     # a state we cannot write costs the next checkpoint a full render
        from engram import logs as _logs
        _logs.swallowed("digest", "writing the checkpoint render state", exc, advisory=True)

def _render_turn(e: dict) -> list[str]:
    """ONE turn in the `discussion` page shape — the only writer of a turn block, shared by
    `render_session_page` and `repair_capture`, so a repaired page and a captured one cannot differ in
    shape. Ends with a blank line.
    """
    role, payload, at = e.get("event", ""), e.get("payload") or {}, e.get("at", "")
    lines: list[str] = []
    if role == "tool":
        tool = payload.get("tool") or "tool"
        inp = payload.get("input")
        out = payload.get("output")
        lines.append(f"### {at} · tool · {tool}")
        if inp not in (None, {}):
            lines.append("**input**\n\n```\n" + _fence(json.dumps(inp, ensure_ascii=False, indent=2)) + "\n```")
        if out not in (None, "", {}):
            body = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=2)
            lines.append("**output**\n\n```\n" + _fence(body) + "\n```")
    else:
        lines.append(f"### {at} · {role or 'turn'}")
        lines.append(_quote(_defang(payload.get("text", ""))))
    lines.append("")
    return lines


def _fence(text: str) -> str:
    """Make text safe INSIDE a code fence — the only escape that matters is a fence of its own."""
    return re.sub(r"`{3,}", "``", text)


def _queue_dir(store: Store) -> Path:
    return store.root / "digest-queue"


def queued_digests(store: Store) -> list[dict]:
    """Every pending queue entry. A malformed entry is SKIPPED, never fatal — one bad file must not stop
    the drain, or a single corrupt entry silently ends all capture.
    """
    import json
    d = _queue_dir(store)
    if not d.exists():
        return []
    out = []
    for path in sorted(d.glob("*.json")):
        try:
            out.append({**json.loads(path.read_text(encoding="utf-8")), "_path": path})
        except (OSError, ValueError):
            continue
    return out


def _session_key_of(store: Store, fallback: str) -> str:
    """The `session:` a discussion page was written under, else `fallback`."""
    for page in store.pages_dir.glob("discussion-*.md"):
        head = _paths.read_head(page, 400)
        if fallback in head or fallback in page.stem:
            for line in head.splitlines():
                if line.startswith("session: "):
                    return line.split("session: ", 1)[1].strip()
    return fallback


# ── A PAGE THE OLD CAPTURE CORRUPTED IS REPAIRED FROM ITS SOURCE, OR SAYS IT CANNOT BE ───────────────────

REAPPEND_LAG_S = 3600


def _utc(ts: str):
    """A timestamp as aware UTC. The session chain writes NAIVE LOCAL time and the vendor writes UTC;
    comparing them raw is right only on a box whose clock is UTC — this one is, a user's may not be.
    """
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat((ts or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.astimezone()).astimezone(timezone.utc)


def _turn_blocks(text: str) -> tuple[str, list[tuple[str, str, str]]]:
    """A discussion page as `(everything before the first turn, [(at, role, block text)])`, split by the
    ONE header rule `frames.turns_from_page` reads (`frames._TURN`), so the repair and every reader
    agree on what a turn is.
    """
    from engram import frames as _frames
    head: list[str] = []
    blocks: list[list] = []
    for line in text.split("\n"):
        m = _frames._TURN.match(line)
        if m:
            blocks.append([m.group(1).strip(), m.group(2).lower(), [line]])
        elif blocks:
            blocks[-1][2].append(line)
        else:
            head.append(line)
    return "\n".join(head), [(a, r, "\n".join(ls)) for a, r, ls in blocks]


def iter_page(page: Path):
    """A page STREAMED: first `("head", text)` (the frontmatter and lede, small), then one `(at, role,
    block, offset, length)` per turn block, split by the ONE header rule (`frames._TURN`) exactly as
    `_turn_blocks` splits held text. A block's `offset`/`length` are its BYTES in the file, so a writer
    can copy it back without the page ever being held (a 274 MB page read as a str cost 2.6 GB).
    """
    from engram import frames as _frames
    head: list[str] = []
    cur: list | None = None
    off = 0
    with Path(page).open("rb") as fh:
        for raw in fh:
            line = raw.decode("utf-8", errors="replace")
            m = _frames._TURN.match(line.rstrip("\n"))
            if m:
                if cur is None:
                    yield ("head", "".join(head)[:-1] if head else "")
                else:
                    yield (cur[0], cur[1], "".join(cur[3]).rstrip("\n"), cur[2], off - cur[2])
                cur = [m.group(1).strip(), m.group(2).lower(), off, [line]]
            elif cur is None:
                head.append(line)
            else:
                cur[3].append(line)
            off += len(raw)
    if cur is None:
        yield ("head", "".join(head)[:-1] if head else "")
    else:
        yield (cur[0], cur[1], "".join(cur[3]).rstrip("\n"), cur[2], off - cur[2])


def _front(page: Path) -> str:
    """A page's FRONTMATTER only — what the repairs decide on (`fidelity`, the stamps) — never the page."""
    return _paths.read_head(page, 4096).split("\n---\n", 1)[0] + "\n"


def _prose(block: str) -> str:
    """An assistant block's text as `turns_from_page` reads it — the key it is matched on."""
    from engram import frames as _frames
    turns = _frames.turns_from_page(block)
    return turns[0][1] if turns else ""


def member_spans(root, session_id: str) -> tuple[list[tuple[Path, object, object]], str | None]:
    """`([(transcript, lo, hi)], missing)` for each member of the session's conversation
    (`session.chain_of`): its vendor transcript and its SPAN — its own open up to the next session's
    open on the same file. `missing` names the first member whose transcript or open is gone; then the
    spans are not usable. The ONE home of the span rule, for `repair_capture` and `dedupe_capture`.
    """
    from engram import session as _session
    from engram.advise import adapters as _adapters
    store = Store(root)
    chain = Chain(store.chain_path("session"))
    sessions = _session.sessions_from(chain)
    by_id = {s.id: s for s in sessions}
    ad = _adapters.get()
    spans = []
    for m in _session.chain_of(chain, session_id):
        rec = by_id.get(m)
        t = ad.transcript_for(rec.alias) if rec and rec.alias else None
        lo = _utc(rec.start) if rec else None
        if t is None or lo is None:
            return [], m
        on_file = sorted(x for x in (_utc(s.start) for s in sessions if s.alias == rec.alias and s.start) if x)
        spans.append((t, lo, next((x for x in on_file if x > lo), None)))
    return spans, None


def repair_capture(root, session_id: str, *, apply: bool = False) -> dict:
    """Check ONE live page against its source, and — with `apply` — repair it or say it cannot be."""
    from engram import frames as _frames
    from engram.advise import adapters as _adapters
    store = Store(root)
    page = next((p for p in store.pages_dir.glob("discussion-*.md")
                 if f"session: {session_id}" in _paths.read_head(p, 400)), None)
    if page is None:
        return {"verdict": "no-page"}
    front = _front(page)
    if "\nfidelity: live\n" not in front:
        return {"verdict": "not-live"}
    spans, missing = member_spans(root, session_id)
    if missing is not None:
        if apply:
            _frames.stamp_metadata(page, "capture_check", f"unmeasurable {date.today().isoformat()}")
        return {"verdict": "unmeasurable", "missing": missing}
    src: dict[str, list] = {}                   # prose -> EVERY source time, across every member's file
    for t, _lo, _hi in spans:
        for e in _adapters.events_from_transcript(t):
            said = (e.get("payload") or {}).get("text") if e.get("event") == "assistant" else None
            at = _utc(e.get("at", "")) if said else None
            if at is None:
                continue
            src.setdefault(said.strip()[:200], []).append(at)
    late = before = 0
    for item in iter_page(page):                # streamed — the page is never held
        if item[0] == "head" or item[1] != "assistant":
            continue
        at, _role, block = item[0], item[1], item[2]
        before += 1
        prose = _prose(block).strip()
        if prose.startswith(("[ran ", "[output]")):
            continue
        # Judged by the NEAREST source record, never the earliest: a reply said more than once ("Done.") matched to its
        # first occurrence looked re-appended hours later, and a repaired page failed its own idempotence re-run (31
        # turns on 9 pages, every one a repeated text). Late = NO occurrence within the lag before the page's stamp.
        seen, stamped = src.get(prose[:200]), _utc(at)
        if seen and stamped is not None and not any((stamped - s).total_seconds() < REAPPEND_LAG_S for s in seen):
            late += 1
    if not late:
        if apply and not _frames_field(front, "capture_check").startswith("repaired"):
            _frames.stamp_metadata(page, "capture_check", f"clean {date.today().isoformat()}")
        return {"verdict": "clean", "reappended": 0, "before": before, "after": before}
    # THE rebuild — the whole transcript-derived half, tool turns included. This rebuilt PROSE only
    # (`span_events`), and every page it repaired lost its tool record.
    turns = _span_turns(spans)
    result = {"verdict": "repaired", "reappended": late, "before": before, "after": len(turns)}
    if apply:
        _portable_rename.replace(_rewrite(page, turns=turns, stamp=("capture_check", f"repaired {date.today().isoformat()}")),
                                 page)   # staged-rename: a rewrite written whole by the one writer, swapped over the page
    return result


#: the day the vendor's `api-request-blob` copies began (Claude Code 2.1.310): no transcript written before it
#: holds one. A page whose session opened before it is a FIDELITY CONTROL for `dedupe_capture` — not because it has no
#: copies (a killed capture pass re-appends) but because every turn on it must find its source and back.
VENDOR_COPIES_FROM = "2026-10-22"


def _copy_key(prose: str) -> str:
    """One key for a page turn and a source turn alike: the page writer's own redaction over the prose
    `turns_from_page` reads. The first comparator keyed the REDACTED page against the raw source and
    refused its own control.
    """
    from engram import secrets as _secrets
    return _secrets.redact(prose.strip())[0].strip()


def _span_turns(spans) -> list[tuple[object, str]]:
    """`[(source time, text)]` — the source's ASSISTANT turns inside each member's span, prose and tool
    turns alike (`timed_messages_from_transcript`: the type-admitted importer, capture's one rendering),
    in source order.
    """
    from engram.advise import adapters as _adapters
    out = []
    for t, lo, hi in spans:
        for at, role, said in _adapters.timed_messages_from_transcript(t):
            u = _utc(at)
            if role == "assistant" and u is not None and u >= lo and (hi is None or u < hi):
                out.append((u, said))
    return out


def _assistant_divergence(page: Path, turns) -> dict:
    """THE comparator: a page's assistant turns against its source's, one redacted key on both sides —
    STREAMED (the page is never held). `drop` = the positions of the copies (a key the page holds MORE
    of than its source; the LAST occurrences); `page_only` / `source_only` = what one side holds that
    the other does not.
    """
    from collections import Counter
    want: Counter = Counter()
    for u, said in turns:
        block = "\n".join(_render_turn({"at": u.strftime("%Y-%m-%dT%H:%M:%SZ"), "event": "assistant",
                                         "payload": {"text": said}}))
        want[_copy_key(_prose(block))] += 1
    positions: dict[str, list[int]] = {}
    for pos, item in enumerate(x for x in iter_page(page) if x[0] != "head"):
        if item[1] == "assistant":
            positions.setdefault(_copy_key(_prose(item[2])), []).append(pos)
    have = {k: len(v) for k, v in positions.items()}
    drop: set[int] = set()
    for k, w in want.items():
        if have.get(k, 0) > w:
            drop.update(positions[k][w - have[k]:])
    return {"drop": drop, "copies": len(drop),
            "page_only": sum(n for k, n in have.items() if not want.get(k)),
            "source_only": sum(w - have.get(k, 0) for k, w in want.items() if have.get(k, 0) < w)}


def _graftable(page: Path, also_from: Path) -> list[tuple]:
    """`(at, offset, length)` of every HOOK-RECORDED block (`user`/`tool`, never `assistant`) that
    `also_from` holds and `page` does not, by exact block text. The union a rebuild grafts; streamed,
    never held.
    """
    import hashlib

    def _blocks(p):
        items = iter_page(p)
        next(items)                                # the head is not a turn
        return items

    def _key(block: str) -> bytes:
        return hashlib.blake2b(block.encode("utf-8", errors="replace"), digest_size=16).digest()

    have = {_key(block) for _at, role, block, *_ in _blocks(page) if role != "assistant"}
    return [(at, offset, length) for at, role, block, offset, length in _blocks(also_from)
            if role != "assistant" and _key(block) not in have]


def _rewrite(page: Path, *, turns=None, drop=frozenset(), stamp: tuple[str, str] | None = None,
             graft: "tuple[Path, list] | None" = None) -> Path:
    """The page REWRITTEN to a staged file beside it, block by block, never held; returns the staged path."""
    from engram import frames as _frames
    from engram import secrets as _secrets
    from engram.paths import atomic_write_stream
    items = iter_page(page)
    head = next(items)[1]
    kept: list[tuple] = []
    for pos, (at, role, _block, offset, length) in enumerate(items):
        if turns is not None and role == "assistant" or turns is None and pos in drop:
            continue
        kept.append((_utc(at), 0, pos, offset, length, None, 0))
    if graft and turns is not None:            # the OTHER page's hook turns, after this page's own at a tie
        kept += [(_utc(at), 0, 10 ** 9 + i, offset, length, None, 1) for i, (at, offset, length) in enumerate(graft[1])]
    if turns is not None:
        new = [(u, 1, i, 0, 0, said, 0) for i, (u, said) in enumerate(sorted(turns, key=lambda x: x[0]))]
        order = sorted(kept + new, key=lambda x: (x[0] or _utc("1970-01-01T00:00:00Z"), x[1], x[2]))
        total = len(order)
        head = re.sub(r"\*\*\d+\*\* recorded events", lambda _m: f"**{total}** recorded events", head, count=1)
    else:                                       # the copy removal subtracts what it removed from the page's own count
        order = kept
        head = re.sub(r"\*\*(\d+)\*\* recorded events",
                      lambda m: f"**{int(m.group(1)) - len(drop)}** recorded events", head, count=1)
    if stamp and "\n---\n" in head:
        front, rest = head.split("\n---\n", 1)
        head = (_frames.stamped_head(front, *stamp) or front) + "\n---\n" + rest

    def _chunks():
        if turns is None:
            yield head + "\n"
        else:
            yield _secrets.redact(head)[0] + "\n"
        with Path(page).open("rb") as own, Path(graft[0] if graft else page).open("rb") as other:
            for n, (_u, _new, _pos, offset, length, said, origin) in enumerate(order):
                src = other if origin else own
                if turns is None:              # the exact inverse of the split: `"\n".join([head] + kept blocks)`
                    src.seek(offset)
                    raw = src.read(length)
                    yield (b"\n" if n else b"") + (raw[:-1] if raw.endswith(b"\n") else raw)
                    continue
                if said is None:
                    src.seek(offset)
                    block = src.read(length).decode("utf-8", errors="replace").rstrip("\n")
                else:
                    block = "\n".join(_render_turn({"at": _u.strftime("%Y-%m-%dT%H:%M:%SZ"), "event": "assistant",
                                                     "payload": {"text": said}})).rstrip("\n")
                yield ("\n" if n else "") + _secrets.redact(block)[0] + "\n"

    staged = partial_path(Path(page))    # the one grammar — a rewrite left by a killed repair is swept
    atomic_write_stream(staged, _chunks())
    return staged


def rebuild_capture(root, session_id: str, *, apply: bool = False, also_from: "Path | None" = None) -> dict:
    """Rebuild ONE live page's transcript-derived half when it diverges from its source; with `apply`,
    write it — but only once the rebuilt text reads FAITHFUL (the comparator: no copy, nothing on one
    side only). A page that is already faithful is left; a page stamped `repaired` lost its tool turns
    and its transcript and is skipped; a missing transcript is `unmeasurable`. Returns `{verdict, added,
    removed}`.
    """
    from collections import Counter
    from engram import frames as _frames
    store = Store(root)
    page = next((p for p in store.pages_dir.glob("discussion-*.md")
                 if f"session: {session_id}" in _paths.read_head(p, 400)), None)
    if page is None:
        return {"verdict": "no-page"}
    front = _front(page)
    if "\nfidelity: live\n" not in front:
        return {"verdict": "not-live"}
    if _frames_field(front, "capture_check").startswith("repaired"):
        return {"verdict": "repaired"}
    spans, missing = member_spans(root, session_id)
    if missing is not None:
        return {"verdict": "unmeasurable", "missing": missing}
    turns = _span_turns(spans)                  # the transcript is read ONCE for the whole page
    before = _assistant_divergence(page, turns)
    # `also_from`: another page of this conversation whose HOOK-recorded turns this one lacks are grafted
    graft = (Path(also_from), _graftable(page, Path(also_from))) if also_from else None
    if not (before["copies"] or before["page_only"] or before["source_only"] or (graft and graft[1])):
        return {"verdict": "faithful", "added": 0, "removed": 0}
    # what the rebuild changes, from the comparator: it removes what the page holds alone and its copies, adds the rest
    added = before["source_only"] + (len(graft[1]) if graft else 0)
    removed = before["page_only"] + before["copies"]
    staged = _rewrite(page, turns=turns, graft=graft,
                      stamp=("capture_check", f"rebuilt {date.today().isoformat()} (+{added} −{removed})"))
    try:
        after = _assistant_divergence(staged, turns)
        if after["copies"] or after["page_only"] or after["source_only"]:
            return {"verdict": "refused", "added": 0, "removed": 0, "after": after}
        if apply:
            _portable_rename.replace(staged, page)   # staged-rename: proven faithful, THEN swapped; atomic, same dir
    finally:
        Path(staged).unlink(missing_ok=True)
    return {"verdict": "rebuilt", "added": added, "removed": removed}


def dedupe_capture(root, session_id: str, *, apply: bool = False) -> dict:
    """Remove EXACTLY the copied assistant turns on ONE live page; with `apply`, write it."""
    from collections import Counter
    from engram import frames as _frames
    from engram.advise import adapters as _adapters
    store = Store(root)
    page = next((p for p in store.pages_dir.glob("discussion-*.md")
                 if f"session: {session_id}" in _paths.read_head(p, 400)), None)
    if page is None:
        return {"verdict": "no-page"}
    front = _front(page)
    if "\nfidelity: live\n" not in front:
        return {"verdict": "not-live"}
    if _frames_field(front, "capture_check").startswith("repaired"):
        return {"verdict": "repaired"}
    spans, missing = member_spans(root, session_id)
    if missing is not None:
        if apply and not _frames_field(front, "capture_dedupe"):
            _frames.stamp_metadata(page, "capture_dedupe", f"unmeasurable {date.today().isoformat()}")
        return {"verdict": "unmeasurable", "missing": missing}
    cmp = _assistant_divergence(page, _span_turns(spans))
    drop = cmp["drop"]
    result = {"verdict": "deduplicated" if drop else "clean", "copies": len(drop),
              "page_only": cmp["page_only"], "source_only": cmp["source_only"]}
    if apply and drop:
        _portable_rename.replace(_rewrite(page, drop=drop, stamp=("capture_dedupe",   # staged-rename: as above
                                                    f"deduplicated {date.today().isoformat()} ({len(drop)} copies)")), page)
    elif apply and not _frames_field(front, "capture_dedupe"):
        _frames.stamp_metadata(page, "capture_dedupe", f"clean {date.today().isoformat()}")
    return result


def _frames_field(text: str, key: str) -> str:
    m = re.search(rf"^{re.escape(key)}:\s*(.*)$", text.split("\n---\n", 1)[0], re.M)
    return m.group(1) if m else ""

