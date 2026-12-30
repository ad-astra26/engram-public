"""Procedural memory that can be RECALLED — the `proc`/`epi`/`mile` note surface."""
from __future__ import annotations

from engram import naming
from engram.naming import slug

import re
from datetime import date
from pathlib import Path

from engram import projects as _projects

from engram.chain import Chain, content_hash
from engram.store import Store
from engram import pending as _pending

#: The ACT-R sidechains a note may target, and the page `kind` each produces. `idea` is absent on
#: purpose: it has its own richer entrypoint (`engram idea`) that also records attribution.
NOTE_KINDS = {"proc": "proc", "epi": "epi", "mile": "mile"}

#: A command is the EXECUTABLE subtype of procedural memory, so it rides the `proc` sidechain
#: and gets its own page `kind` for ranking and for the advisor to label its cards.
COMMAND_KIND = "command"


def render_page(frontmatter: list[str], body: str) -> str:
    """Assemble the page file: `---` frontmatter block, then the body. Kept separate from the write so the
    page's exact bytes are testable without touching a store.
    """
    return "---\n" + "\n".join(frontmatter) + "\n---\n" + body


def record_note(root: Path, chain: str, text: str, project: str | None = None,
                *, writer: str) -> Path:
    """Write a recallable page for `text` and seal the matching event on the `chain` sidechain."""
    # a note IS made in a session — same contract as every other door (enrichment, fails
    # open, key omitted when unresolvable).
    if chain not in NOTE_KINDS:
        raise ValueError(f"chain must be one of {sorted(NOTE_KINDS)}, got {chain!r}")
    store = Store(root)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    name = naming.page_name(chain, text, fallback="note")

    fm = [f"name: {name}", f"kind: {NOTE_KINDS[chain]}",
          f"projects: [{_require_project(project, 'record_note')}]",
          f"created: {date.today().isoformat()}", "source_authority: inferred"]
    try:
        from engram import session as _session
        _sid = _session.current(root)
        if _sid:
            fm.append(f"session: {_sid}")
    except Exception as _exc:      # noqa: BLE001 — a label may never destroy the note it labels
        from engram import logs as _logs
        _logs.swallowed("procedural", "resolving the session for a note", _exc)
    # The FIRST body line is the page's lede, and the lede is what the index row carries — so it is
    # the only text the router and the advisor can match on. The note's own words go first,
    # verbatim: any preamble here would displace the content from the one line that is searchable.
    body = f"{text}\n\n*Recorded on the `{chain}` sidechain — procedural/episodic memory, recalled when the task arises.*\n"
    page = store.pages_dir / f"{name}.md"
    fm.append(f"writer: {writer}")               # who wrote it, declared
    _pending.write_page(page, render_page(fm, body), credentials=_pending.REFUSE)   # a note is typed by its author

    Chain(store.chain_path(chain)).append("note", name, content_hash(text))
    return page


def _require_project(project: "str | None", what: str) -> str:
    if not (project or "").strip():
        raise ValueError(
            f"{what} needs an explicit project. This writer runs in background jobs whose cwd is "
            f"$HOME, so guessing from the process directory files pages under the home directory "
            f"(it filed pages there before this check). Pass the project the work was observed in, or call "
            f"`projects.resolve_here(root)` at the CALL SITE to mean this process's directory ON "
            f"PURPOSE.")
    return project


def record_command(root: Path, command: str, why: str, project: str | None = None,
                   links: list[str] | None = None, caveat: str = "", *, writer: str) -> Path:
    """Capture a reusable command as a recallable `command` page on the `proc` sidechain."""
    from engram import schema, secrets

    findings = secrets.scan(command)
    if findings:
        raise ValueError("refusing to store a command that carries a credential: "
                         + ", ".join(f"{f.kind} ({f.where})" for f in findings))

    store = Store(root)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    name = naming.page_name("cmd", why or command, fallback="note")

    page = store.pages_dir / f"{name}.md"
    _extra: dict = {"writer": writer}            # who wrote it, declared
    try:
        from engram import session as _session
        _sid = _session.current(root)
        if _sid:
            _extra["session"] = _sid
    except Exception as _exc:      # noqa: BLE001 — a label may never destroy the page it labels
        from engram import logs as _logs
        _logs.swallowed("procedural", "resolving the session for a command page", _exc)
    _pending.write_page(page,
        schema.render(COMMAND_KIND,
                      {"intent": why or command, "run": command, "caveat": caveat},
                      name=name, projects=[_require_project(project, "record_command")],
                      created=date.today().isoformat(), links=links, extra=_extra), credentials=_pending.WRITER)

    Chain(store.chain_path("proc")).append("command", name, content_hash(command))
    return page
