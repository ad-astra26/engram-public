"""The Model Context Protocol server — Engram's universal adapter to every MCP-capable AI CLI."""
from __future__ import annotations

import json
from pathlib import Path
from typing import IO

from engram import router as _router   # the answer budget `engram_ask`'s description states is the reader's, read here

#: The MCP protocol revision we speak. Advertised in `initialize`; hosts negotiate against it.
PROTOCOL_VERSION = "2024-11-05"

#: The recall tool. Its input schema is what a host shows the model; keep it tight — a query, optional k.
ENGRAM_ASK_TOOL = {
    "name": "engram_ask",
    "description": (
        # what the reader DOES, in the words a session meets first. `@N` and `@N:C` are left to
        # `engram ask --help`: every line of an answer carries the exact address, so nobody composes one, and this
        # text rides on every request.
        "Recall from Engram — Claude's private, cross-project memory of linked pages (decisions, gotchas, "
        "systems, past sessions). Ask before re-deriving. `query` is a QUESTION — the answer cites the most "
        "relevant pages, `[[name]]` and one line each — or an ADDRESS, which opens the page itself: `name` or "
        "`name#section`. An opened answer is never cut and holds at most about "
        f"{_router.ASK_TEXT_BUDGET_CHARS:,} characters of the page: what does not fit is named in lines that say "
        "what it is, how large, and end `engram ask \"<address>\"` — pass that address as `query` to read it. "
        "A question reaches every project: when you know what you are looking for, narrow it "
        "with `kinds` and `project`. When more matched than fit, a line `↳ not it?` under the answer names the "
        "kinds and the projects of the next candidates: when the answer is not what you wanted, ask again with "
        "one of them."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string",
                      "description": ("A question in your own words — or an address: a page's name, `name#section`, "
                                      "or the address a line of an earlier answer ends with.")},
            "k": {"type": "integer", "description": "Max pages to return (default: the store's config)."},
            # the two filters the command line has. A parameter the schema does not show is one no session uses.
            "kinds": {"type": "array", "items": {"type": "string"},
                      "description": ("Narrow to these kinds, e.g. [\"infra\"] for where something is, "
                                      "[\"decision\", \"deferred\"] for what was settled, [\"gotcha\", \"fix\"] "
                                      "for what went wrong before. Only they compete for the places.")},
            "project": {"type": "string",
                        "description": ("Narrow to one project: its name, `here` (this folder's project) or `box` "
                                        "(pages scoped to this machine). Default `all`: every project.")},
            "text": {
                "type": "boolean",
                "description": ("Also return each cited page's own TEXT, bounded. Default false: "
                                "the answer is page NAMES, and bodies are an explicit ask "
                                "(an unbounded injection was refused at 79% of a 56 KB payload)."),
            },
            "session": {
                "type": "string",
                "description": ("A session id (or a prefix of at least 8 characters) — returns THAT "
                                "CONVERSATION's pages, following a resume to its continuation. `query` is "
                                "ignored with it. An ambiguous prefix is refused, never guessed."),
            },
            "from_advisor": {
                "type": "boolean",
                "description": ("Set true when this ask is you ACTING ON AN ADVISOR CARD (the card "
                                "names it). Attributes the read to that card so its usefulness is "
                                "observed rather than guessed. Leave unset for a cold recall."),
            },
        },
        "required": ["query"],
    },
}

#: Record an idea with HONEST attribution. `origin` is required and unguessable by the server on
#: purpose — attribution on the idea chain is honest both ways (do not reflexively credit the maker
#: for your own ideas, and do not over-credit yourself), so the caller must state it.
ENGRAM_IDEA_TOOL = {
    "name": "engram_idea",
    "description": (
        "Record a durable idea or optimization on Engram's idea chain, with honest attribution. "
        "Use it for the bounded ideation pass — a genuine idea that arose from real work. "
        "'No idea this session' is a valid outcome; do not invent one to fill the slot."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "The idea, in one sentence."},
            "origin": {"type": "string", "enum": ["claude", "maker", "joint"],
                       "description": "WHO had it. Be honest both ways — this is a provenance claim."},
            "project": {"type": "string", "description": "Project it belongs to (default: cwd name)."},
            "status": {"type": "string", "enum": ["proposed", "implemented"], "default": "proposed"},
            "implements": {"type": "string", "description": "Commit/claim it shipped as, if implemented."},
        },
        "required": ["text", "origin"],
    },
}

def _authorable_kinds() -> set[str]:
    """The kinds a caller may actually write — the ONE home, read at tool-description time."""
    from engram import schema
    return set(schema.authorable())


#: Append a note to one of the four chains. Sealed like any other chain entry.
ENGRAM_NOTE_TOOL = {
    "name": "engram_note",
    "description": (
        "Append a note to an Engram chain: 'proc' (procedural/how-to), 'epi' (episodic/what happened), "
        "'idea', or 'mile' (milestone). The note is sealed to the hash chain."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "chain": {"type": "string", "enum": ["proc", "epi", "idea", "mile"]},
            "text": {"type": "string", "description": "The note."},
        },
        "required": ["chain", "text"],
    },
}

def _slot_read_boundary() -> str:
    """`schema.SLOT_READ_BOUNDARY`, imported the way `_engram_save_tool` imports the schema."""
    from engram import schema
    return schema.SLOT_READ_BOUNDARY


ENGRAM_ARC_SO_FAR_TOOL = {
    "name": "engram_arc_so_far",
    "description": (
        "Save THIS session's arc — where you got to and what the next session should do first. "
        "Survives a context compaction and is the frame the next session starts from. Repeated "
        "calls UPDATE the same page, so call it whenever context is about to be lost. "
        "`did` = what the session was ABOUT (never a list of edits — the trace already proves what "
        "was touched and proves no reason). `next` = INSTRUCTIONS TO YOURSELF, leading with any "
        "BLOCKER, written as the action it blocks. `priority` is one of high|low|deferred and "
        "`priority_source` is stated when the USER said it, inferred when it is your reading — a "
        "stated priority outranks your judgement. A `deferred` REQUIRES a `tripwire`: the condition "
        "that flips it to must-do. "
        "On an EXISTING arc every slot is optional — an omitted slot is carried unchanged; with no arc yet, "
        "`did`, `next`, `priority` and `priority_source` are required. "
        f"{_slot_read_boundary()}"
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "did": {"type": "string", "description": "What this session was ACTUALLY about."},
            "session": {"type": "string",
                        "description": "The session id to write the arc for. The Stop block prints "
                                       "it in the call it gives you — pass it. Without it engram "
                                       "infers the session, and with more than one open in a project "
                                       "it refuses rather than guess."},
            "next": {"type": "string",
                     "description": "The one thing the next session should do first, and why."},
            "priority": {"type": "string", "enum": ["high", "low", "deferred"]},
            "priority_source": {"type": "string", "enum": ["stated", "inferred"]},
            "tripwire": {"type": "string",
                         "description": "REQUIRED when priority is deferred: what flips it to must-do."},
            "also": {"type": "string",
                     "description": "What ELSE this session leaves owed, separated by ` | `, at "
                                    "most three. `next` is the ONE blocker; these would otherwise "
                                    "be lost, because the superarc derives what is owed from arcs' "
                                    "`next` fields and a session can contribute only one."},
            "avoid": {"type": "string",
                      "description": "The DEAD ENDS — what the next session must NOT re-do, "
                                     "separated by ` | `, at most three, each WITH its reason. The "
                                     "highest-value line on the card and the only one that competes "
                                     "with nothing: no handout, ledger or spec records what was "
                                     "tried and killed."},
            "closes": {"type": "string",
                       "description": "Comma-separated ids of earlier arcs whose `next` this session "
                                      "kept. A CLAIM, not a proof — nothing verifies it."},
            "confirm": {"type": "string",
                        "description": "Comma-separated slots you CHECKED and are leaving unchanged, "
                                       "e.g. `did,next`. Omission alone cannot tell 'I read it and it "
                                       "still holds' from 'I forgot'; this records which it was."},
            "project": {"type": "string", "description": "Override the project (default: inferred)."},
        },
        # 🔑 EMPTY on purpose. Required-ness has ONE home, the CLI: with no arc
        # yet it refuses a missing `did`/`next`/`priority`/`priority_source`; on an existing arc an omitted slot is
        # CARRIED. A stricter list here refused the exact call the Stop block prints.
        "required": [],
    },
}

ENGRAM_STATS_TOOL = {
    "name": "engram_stats",
    "description": (
        "Live Engram health and what it has saved you: pages held, tokens of file-reading avoided "
        "(net of Engram's own injection + LLM cost), sessions captured, advisor offer rate, and "
        "chain/anchor/permission integrity. Read-only. Conservative lower bounds, never estimates "
        "that flatter the system."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "json": {"type": "boolean",
                     "description": "Return machine-readable JSON instead of the human summary."},
        },
    },
}

def _engram_save_tool() -> dict:
    from engram import schema
    per_kind = {k: {s.name: s.help for s in schema.get(k).slots} for k in schema.authorable()}
    required = {k: list(schema.get(k).required_slots) for k in schema.authorable()}
    return {
        "name": "engram_save",
        "description": (
            "Capture a typed engram — the fast path, two seconds, no template lookup. Everything "
            "except the judgement slots is machine-filled (name, dates, project, provenance). "
            f"Slots per kind, each with what it is FOR — read it before filling it: {per_kind}. "
            f"Required: {required}. "
            "Refuses a near-duplicate and names the page to add to with `engram_extend`; `force` saves it "
            "anyway when it really is a different thing. Saved `provisional` until confirmed. "
            "A password or a key is never saved here: the person stores it with `engram secret add <name>` in their own "
            "terminal, and a command uses it with `engram secret run <name> -- <command>`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(schema.authorable())},
                "slots": {"type": "object",
                          "description": "the type's judgement slots, e.g. "
                                         "{\"trap\": …, \"tell\": …, \"fix\": …}"},
                "project": {"type": "string", "description": "defaults to the cwd's name"},
                "force": {"type": "boolean",
                          "description": "save although a page already covers it — only for a different thing"},
                "context": {"type": "string",
                            "description": "the prompt, error or command in flight when you learned this, in one "
                                           "line: the words a later question will find the page by"},
            },
            "required": ["kind", "slots"],
        },
    }


ENGRAM_SAVE_TOOL = _engram_save_tool()

#: the way out a refused duplicate names, on the door it was refused through. ONE sentence: every session
#: reads every tool's description, whether or not it ever saves.
ENGRAM_EXTEND_TOOL = {
    "name": "engram_extend",
    "description": "Add text to slots of a page that already exists, in place — what `engram_save` sends you to "
                   "when it refuses a near-duplicate.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "page": {"type": "string", "description": "the page's name, or a fragment of it"},
            "slots": {"type": "object",
                      "description": "slot → the text to append, e.g. {\"fix\": …}; the page's kind decides its slots"},
        },
        "required": ["page", "slots"],
    },
}

#: a human OR AN AGENT renders the verdict. Exposed over MCP so the agent that noticed a
#: bad recall can judge it **in the same turn**, rather than telling the user to run a shell command.
#: That matters: the moment a wrong card is spotted is the only moment anyone knows it was wrong.
ENGRAM_JUDGE_TOOL = {
    "name": "engram_judge",
    "description": (
        "Render a verdict on a DISPUTED Engram link — one that was offered repeatedly and never used. "
        "'denied' = the page does answer that question (clears the suspicion, restores full standing). "
        "'confirmed' = it does not (the link loses precedence but is NEVER deleted, and the verdict "
        "expires). Node ids and disputed engrams are listed in the store's context_disputes.txt."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "node": {"type": "string", "description": "the context node id"},
            "engram": {"type": "string", "description": "the disputed engram's name"},
            "verdict": {"type": "string", "enum": ["confirmed", "denied"]},
            "why": {"type": "string", "description": "one line: why (recorded on the link)"},
        },
        "required": ["node", "engram", "verdict"],
    },
}


ENGRAM_WORK_CLAIM_TOOL = {
    "name": "engram_work_claim",
    "description": (
        "Say what you are touching, so a parallel session can decide whether to wait. ONE line, "
        "starting with an intent verb: editing / reading / blocking / reviewing / refactoring / "
        "deleting. Call it at the FIRST EDIT of a subsystem — NOT at session open, where you do not "
        "yet know what you will touch and a vague claim is noise that trains everyone to ignore the "
        "ledger. `work-auto` already records THAT you touched a file from git status; what it "
        "cannot know is WHY, and the why is the half only you have."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "subsystem": {"type": "string",
                          "description": "The file, module or arc you are working on — the "
                                         "coordination key. Overlapping paths contend."},
            "claim": {"type": "string",
                      "description": "One line, intent verb first: 'editing: the observe path'."},
            "project": {"type": "string", "description": "Override the project (default: inferred)."},
        },
        "required": ["subsystem", "claim"],
    },
}

ENGRAM_WORK_DONE_TOOL = {
    "name": "engram_work_done",
    "description": (
        "Mark a claimed subsystem FINISHED — and this is the moment engram asks you for the arc. "
        "A completion is the only trigger for that ask: at a boundary `did` has a subject and "
        "`next` has a candidate, and away from one neither does, which is why nothing nags you "
        "between them. The `note` is the REASON the work mattered — the trace keeps every file and "
        "command and keeps no why, so one honest line now is one you do not have to reconstruct "
        "later; it is quoted back to you verbatim in the draft. Done is not release: done says "
        "'there is something to hand over', release says 'another session may take this', and the "
        "close does that for you."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "subsystem": {"type": "string",
                          "description": "The subsystem you claimed and have now finished."},
            "note": {"type": "string",
                     "description": "One line: what actually landed, and why it mattered."},
            "problem": {"type": "string",
                        "description": "Optional: what was being solved. With `note` it becomes this "
                                       "piece of work's frame, written from your words, not reconstructed."},
            "ruled_out": {"type": "string",
                          "description": "Optional: what was tried and ruled out, ';;'-separated."},
        },
        "required": ["subsystem", "note"],
    }
}

TOOLS = [ENGRAM_ASK_TOOL, ENGRAM_IDEA_TOOL, ENGRAM_NOTE_TOOL, ENGRAM_STATS_TOOL, ENGRAM_JUDGE_TOOL,
         ENGRAM_ARC_SO_FAR_TOOL,
         ENGRAM_SAVE_TOOL, ENGRAM_EXTEND_TOOL,
         # 🔑 The work ledger reaches every terminal, not only ones with a shell:
         # `work-done` is the ONE moment the arc is asked for.
         ENGRAM_WORK_CLAIM_TOOL, ENGRAM_WORK_DONE_TOOL]


def _server_version() -> str:
    """What `initialize` tells a client it is talking to: the code's own version."""
    import engram
    return engram.__version__


def _result(mid: object, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid: object, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


_DEFAULT_CALL_BUDGET_S = 45.0

#: Env override, for a host whose bound is not ours. Read per call rather than frozen at import, so a
#: value can be corrected without restarting a live server.
_BUDGET_ENV = "ENGRAM_MCP_CALL_BUDGET_S"


def _call_budget_s() -> float:
    """The wall-clock budget for one tool call. ONE answer to *"how long may a tool take?"*."""
    import os
    try:
        v = float(os.environ.get(_BUDGET_ENV, "") or _DEFAULT_CALL_BUDGET_S)
    except ValueError:
        return _DEFAULT_CALL_BUDGET_S
    return v if v > 0 else _DEFAULT_CALL_BUDGET_S


def _child_budget_s() -> float:
    """The budget handed to a DELEGATED child — deliberately under the outer one."""
    return _call_budget_s() * 0.9


CALL_EVENT = "mcp-call"


def _slow_s() -> float:
    """A call past this is recorded though it succeeded: the host's kill window starts at ~20 s (see the
    budget above).
    """
    return min(20.0, _call_budget_s() * 0.5)


#: WHERE a failed or refused call was answered. The tool server turned it away before any command ran ·
#: a command ran and exited · the server itself raised · a newer build's server answered for a tool this one lacks.
ANSWERED_BY_SERVER, ANSWERED_BY_COMMAND, RAISED_IN_SERVER, ANSWERED_BY_DELEGATE = "server", "command", "raised", "delegate"
_WHERES = frozenset({ANSWERED_BY_SERVER, ANSWERED_BY_COMMAND, RAISED_IN_SERVER, ANSWERED_BY_DELEGATE})
#: The longest reason a call record keeps: one line, enough for a check's sentence or three stack lines.
WHY_MAX = 160
#: An argument value shorter than this is left as it is: masking one or two characters would blank the line it sits in.
_MASK_MIN = 3


def _argument_strings(tool: str, args) -> "list[tuple[str, str]]":
    """`(label, text)` for every string the caller sent, at any depth: values, list items, and the KEYS of
    a nested object (a slot's name is the caller's text as much as its content). The label is the
    top-level argument's name when the tool declares one by that name, and `argument` otherwise: an
    undeclared key is the caller's text too.
    """
    from engram import schema as _schema
    declared = next((set((t.get("inputSchema") or {}).get("properties") or {}) for t in TOOLS if t["name"] == tool), set())
    slot_names = {n for k in _schema.authorable() for n in _schema.get(k).slot_names}
    out: list[tuple[str, str]] = []

    def walk(label: str, value) -> None:
        if isinstance(value, str):
            out.append((label, value))
        elif isinstance(value, dict):
            for k, v in value.items():
                if str(k) not in slot_names:
                    walk(label, str(k))
                walk(label, v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(label, v)

    for key, value in (args.items() if isinstance(args, dict) else ()):
        walk(str(key) if key in declared else "argument", value)
    return out


def _masked(text: str, tool: str, args) -> str:
    """`text` with every argument value replaced by `‹its argument's name›` — as the caller wrote it, and
    as `{value!r}` prints it. ONE pass, longest first, so a placeholder is never masked again; the
    tool's own name is kept whole, or a `project` of `engram` would eat it. Exact match only: a value
    the engine transformed before printing it (a page name made from a title) is not found, and the
    reader of this line defangs it.
    """
    import re
    forms: dict[str, str] = {}
    for label, value in _argument_strings(tool, args):
        for form in (value, repr(value)[1:-1]):
            if len(form) >= _MASK_MIN:
                forms.setdefault(form, f"‹{label}›")
    if not forms:
        return text
    keep = [tool] if tool else []
    pattern = "|".join(re.escape(x) for x in keep + sorted(forms, key=len, reverse=True))
    return re.sub(pattern, lambda m: forms.get(m.group(0), m.group(0)) if m.group(0) not in keep else m.group(0), text)


#: What `argparse` puts before a refused command's reason: its usage text first, then `<command>: error: <reason>`.
_USAGE, _ARGPARSE_ERROR = "usage:", ": error: "


def _first_line(text: str) -> str:
    """The one line that says why, cut at `WHY_MAX`: the first line with anything on it — unless the output
    opens with the command's USAGE text, which says how to call it and never what was wrong. Then it is
    the line `argparse` prints after the usage, kept behind whatever led the first line (`REFUSED (exit
    2): `).
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    lead, usage, _rest = lines[0].partition(_USAGE)
    if usage:
        said = next((ln for ln in lines[1:] if _ARGPARSE_ERROR in ln), "")
        if said:
            return (lead + said)[:WHY_MAX]
    return lines[0][:WHY_MAX]


def _died_of(printed: str, exc: "BaseException | None" = None) -> str:
    """`FileNotFoundError — at store.py:1073 in _stream_page ← …`: the exception's TYPE and the engine's
    own lines, innermost first (`lanes.what_failed`, the one reader of a traceback). Never its message:
    a message carries the path or the value that broke it. `""` when `printed` holds no traceback.
    """
    from engram import lanes as _lanes
    if exc is not None:
        import traceback
        printed = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    at = printed.rfind(_lanes._TRACEBACK)
    if at < 0:
        return ""
    said, where = _lanes.what_failed(printed[at:])
    kind = type(exc).__name__ if exc is not None else said.split(":", 1)[0].strip()
    if not kind.replace(".", "").replace("_", "").isalnum():
        kind = "an exception"                           # the last line was not `Type: message`: say no more than is known
    return (f"{kind} — at {where}" if where else kind)[:WHY_MAX]


def _cause(name: str, args, text: str, is_error) -> dict:
    """WHERE a failed or refused call was answered and WHY, in one bounded line with no argument value."""
    if isinstance(is_error, _RanAndFailed):
        if is_error.cause:
            return dict(is_error.cause)                 # a delegated call: said by the build that ran it
        if is_error.raised is not None:
            return {"where": RAISED_IN_SERVER, "why": _died_of("", is_error.raised)}
        why = _died_of(text) or _first_line(_masked(text, name, args))
        if is_error.exit is not None:
            return {"where": ANSWERED_BY_COMMAND, "exit": int(is_error.exit), "why": why}
        return {"where": ANSWERED_BY_COMMAND, "why": why}
    return {"where": ANSWERED_BY_SERVER, "why": _first_line(_masked(text, name, args))}


def _record_call(root: Path, name: str, wall_s: float, is_error, text: str = "", args=None) -> None:
    """Record one failed, timed-out or slow tool call."""
    if not is_error and wall_s < _slow_s():
        return
    import os
    if os.environ.get(_DELEGATED_ENV):
        return                              # a delegated child's call is recorded ONCE, by the server the caller asked
    try:
        from engram import telemetry as _telemetry
        from engram.store import Store as _Store
        timed_out = wall_s >= _child_budget_s()
        refused = not timed_out and (is_error is True or getattr(is_error, "refused", False))
        row = {"tool": str(name), "wall_s": round(wall_s, 2), "error": bool(is_error), "timed_out": timed_out, "refused": refused}
        if is_error and not timed_out:
            row.update(_cause(str(name), args, text, is_error))
        _telemetry.record(_Store(root), CALL_EVENT, row)
    except Exception as exc:                            # noqa: BLE001 — recording never breaks the call it measures
        from engram import logs as _logs
        _logs.swallowed("mcp", "recording a failed or slow tool call", exc)


_CALL_TIMEOUT_S = _DEFAULT_CALL_BUDGET_S * 0.9


#: Where the HOST keeps installed plugins. A module-level name so a test can point it
#: elsewhere — the alternative is a test that mutates the real `~/.claude`.
_CLAUDE_DIR = Path.home() / ".claude"


def _installed_skill_files() -> list[Path]:
    """The `SKILL.md` files of the engram plugin the host has INSTALLED — and nothing else."""
    from engram import installed_plugin as _installed
    files: list[Path] = []
    for inst in _installed.engram_installs(_CLAUDE_DIR):
        files.extend(sorted(inst.install_path.glob("skills/*/SKILL.md")))
    return files


def _build_identity() -> str:
    """A fingerprint of the engram code ON DISK right now."""
    import hashlib
    h = hashlib.sha256()
    try:
        for path in sorted(Path(__file__).resolve().parent.rglob("*.py")):
            h.update(path.name.encode())
            h.update(path.read_bytes())
    except Exception as exc:      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("mcp", "fingerprinting the engram code on disk", exc, advisory=False)
        return "unknown"

    try:
        skills = _installed_skill_files()          # the INSTALLED skill, never a walk of the cache
        for path in skills:
            h.update(path.name.encode())
            h.update(path.read_bytes())
    except (OSError, ValueError):
        pass                              # silent-ok: no plugin installed is a normal state
    return h.hexdigest()[:16]


#: What this process actually loaded, captured once at import. Everything after is compared to it.
_STARTED_WITH = _build_identity()


def _skill_identity() -> str:
    """A fingerprint of the INSTALLED skills alone."""
    import hashlib

    h = hashlib.sha256()
    try:
        skills = _installed_skill_files()          # the INSTALLED skill, never a walk of the cache
        if not skills:
            return "none"                 # nothing installed: a cached-but-uninstalled skill is not the session's
        for path in skills:
            h.update(path.name.encode())
            h.update(path.read_bytes())
    except (OSError, ValueError):
        return "none"                     # silent-ok: no plugin installed is a normal state
    return h.hexdigest()[:16]


#: The surface this process started with, captured once at import.
_SKILL_STARTED_WITH = _skill_identity()


def _installed_roster(root: Path) -> list[dict]:
    """The tool roster as INSTALLED code defines it, not as this process remembers it."""
    out, _failed = _run_installed(root, "mcp", "--print-tools")
    if out.startswith("FAILED"):
        return TOOLS
    try:
        roster = json.loads(out)
    except json.JSONDecodeError:
        return TOOLS
    return roster if isinstance(roster, list) and roster else TOOLS


#: whether this server process has already said the generic "upgraded" note.
_GENERIC_NOTE_SAID = False


def _staleness_note(root: Path) -> str:
    """The nudge, or nothing — and when there IS something, it names WHICH tool went missing."""
    if _build_identity() == _STARTED_WITH:
        return ""
    remembered = {t["name"] for t in TOOLS}
    missing = [t["name"] for t in _installed_roster(root) if t["name"] not in remembered]
    if missing:
        names = ", ".join(f"`{m}`" for m in missing)
        cli = ", ".join(f"`engram {m.removeprefix('engram_')}`" for m in missing)
        return ("⚠️ engram was upgraded since this session started. Answers are current (they run "
                f"against installed code), but this session is MISSING {len(missing)} tool(s) it "
                f"cannot call: {names}. Use the CLI instead ({cli}), or restart the session to pick "
                "them up.")
    if _skill_identity() != _SKILL_STARTED_WITH:
        return ("⚠️ the engram SKILL changed since this session started. This session is still "
                "following the skill it loaded — an older routing table and session-close protocol. "
                "Answers are current (they run against installed code), but the GUIDANCE is not. "
                "Restart the session to pick up the new skill.")
    global _GENERIC_NOTE_SAID
    if _GENERIC_NOTE_SAID:
        return ""
    _GENERIC_NOTE_SAID = True
    return ("⚠️ engram was upgraded since this session started — answers are current (they run "
            "against installed code), but the TOOL LIST this session sees may not be. Restart the "
            "session to pick up changed tools. (Said once.)")


class _RanAndFailed:
    """Truthy marker: the tool RAN and FAILED — as opposed to *the request was invalid*."""

    def __init__(self, refused: bool = False, *, exit: "int | None" = None, raised: "BaseException | None" = None,
                 cause: "dict | None" = None) -> None:
        self.refused = refused
        self.exit, self.raised, self.cause = exit, raised, cause     # what the call record says of it

    def __bool__(self) -> bool:
        return True

    def because(self, *, exit: "int | None" = None, raised: "BaseException | None" = None,
                cause: "dict | None" = None) -> "_RanAndFailed":
        """The same verdict, carrying what ended the call: a command's exit code, the exception this server
        raised, or the cause a delegated server already worked out. The module's two markers stay bare.
        """
        return _RanAndFailed(self.refused, exit=exit, raised=raised, cause=cause)


RAN_AND_FAILED = _RanAndFailed()
#: The command ran and DECLINED — it exited with one of `exits.REFUSALS`. To the host it is the same as
#: `RAN_AND_FAILED`: the model must read the refusal. It is a different marker only so the call is COUNTED as what it
#: was — the engine answering "no" is not the engine failing.
RAN_AND_REFUSED = _RanAndFailed(refused=True)


def _run_installed(root: Path, *argv: str) -> tuple[str, bool | _RanAndFailed]:
    """Run the CLI in a FRESH PROCESS, so the answer comes from INSTALLED code."""
    import os
    import subprocess
    import sys

    env = dict(os.environ)
    from engram import release as _release
    pkg_parent = _release.child_root()          # the CURRENT release, never the one this server started on
    env["PYTHONPATH"] = os.pathsep.join([pkg_parent, env["PYTHONPATH"]]) if env.get("PYTHONPATH") else pkg_parent
    from engram import authoring as _authoring
    env[_authoring.TOOL_DOOR_ENV] = "1"         # a refusal this command makes names what the TOOL door has
    cmd = [sys.executable, "-m", "engram.cli", "--store", str(root), *argv]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=_child_budget_s(), env=env)
    except subprocess.TimeoutExpired:
        return (f"TIMED OUT after {_CALL_TIMEOUT_S}s: `engram {' '.join(argv)}`. ⚠️ The work MAY HAVE "
                f"COMPLETED — the command was killed mid-flight, not refused. CHECK before retrying "
                f"(`engram ask` for a write), and do NOT pass `--force`: if the page landed, forcing "
                f"writes a duplicate.", RAN_AND_FAILED)
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        from engram import exits as _exits
        marker = RAN_AND_REFUSED if proc.returncode in _exits.REFUSALS else RAN_AND_FAILED
        said = "FAILED"
        if marker.refused:
            said = "REFUSED"
        return f"{said} (exit {proc.returncode}): {out or err or '<no output>'}", marker.because(exit=proc.returncode)
    return out, False


def _ask_text(root: Path, query: str, k: int | None, from_advisor: bool = False,
              text: bool = False, session: str = "", kinds: "tuple[str, ...]" = (),
              project: str = "") -> tuple[str, bool | _RanAndFailed]:
    """The CLI's own `ask` output, verbatim — citations and the summary line the CLI prints — and whether
    the command answered at all: this returned the text alone, so an ask whose command failed or timed
    out reached the model as an answer and was counted nowhere.
    """
    argv = ["ask", query] + (["-k", str(k)] if k is not None else [])
    for kind in kinds:
        argv += ["--kind", kind]          # the kind scope, as the command line states it
    if project:
        argv += ["--project", project]
    if session:
        argv += ["--session", session]    # the handle, through the SAME door as the CLI
    if text:
        argv.append("--text")             # the pull, under the same explicit verb
    if from_advisor:
        argv.append("--from-advisor")     # the funnel's `pulled` stage: the CLI seals it; this path only says so
    out, failed = _run_installed(root, *argv)
    if failed:
        return out, failed
    from engram import opened as _opened
    if out.startswith((_opened.OPENED_LEAD, _opened.NOT_OPENED_LEAD)):
        return out, False                 # an ADDRESS — the page is the answer, whole; nothing was searched
    invite = f'  ↳ nothing here answered it?  engram missed "{query}"'
    if not out:
        return f"No Engram pages matched {query!r}.\n{invite}", False
    if text:
        return (out if out.rstrip().endswith(invite.strip()) else f"{out}\n{invite}"), False
    # the line that leads on is kept too: it says where the other candidates are
    lines = [l for l in out.splitlines() if l.startswith(("[[", "(", _router.NARROW_LEAD))]
    return (("\n".join(lines) + f"\n{invite}") if lines else out), False


_DISPATCHABLE = frozenset({"engram_ask", "engram_idea", "engram_note", "engram_judge",
                           "engram_arc_so_far", "engram_work_claim", "engram_work_done",
                           "engram_stats", "engram_save", "engram_extend"})

#: Set in the child so delegation cannot recurse. Without it, a name neither parent nor child knows
#: would fork forever — the child would delegate to a grandchild, and so on.
_DELEGATED_ENV = "ENGRAM_MCP_DELEGATED"

#: How a delegated child tells its parent that the tool it ran REFUSED. The parent is the one that counts the
#: call, and a refusal is counted apart from a failure. Written only by a delegated child, under MCP's own
#: `_meta` member, so no host is ever sent it.
_REFUSED_META = "engram/refused"
#: and what the child worked out about a call that failed: only the child holds the exception it raised.
_CAUSE_META = "engram/cause"


def _cause_said(meta: dict) -> "dict | None":
    """The cause a delegated server sent, held to this record's own bounds: a known `where`, one bounded
    line, an integer exit. Anything else is dropped and this server works the cause out from the text it
    was handed.
    """
    said = meta.get(_CAUSE_META)
    if not isinstance(said, dict) or not isinstance(said.get("why"), str):
        return None
    out: dict = {"where": said.get("where") if said.get("where") in _WHERES - {ANSWERED_BY_DELEGATE} else ANSWERED_BY_DELEGATE,
                 "why": _first_line(said["why"])}
    if isinstance(said.get("exit"), int) and not isinstance(said.get("exit"), bool):
        out["exit"] = said["exit"]
    return out


def _delegate_call(root: Path, name: str, args: dict) -> tuple[str, bool]:
    """Hand a tool this process cannot DISPATCH to installed code, whole."""
    import os
    import subprocess
    import sys

    if os.environ.get(_DELEGATED_ENV):
        return f"unknown tool {name!r}", True

    env = dict(os.environ)
    from engram import release as _release
    pkg_parent = _release.child_root()          # the CURRENT release, never the one this server started on
    env["PYTHONPATH"] = os.pathsep.join([pkg_parent, env["PYTHONPATH"]]) if env.get("PYTHONPATH") else pkg_parent
    env[_DELEGATED_ENV] = "1"
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": name, "arguments": args}})
    try:
        proc = subprocess.run([sys.executable, "-m", "engram.cli", "--store", str(root), "mcp"],
                              input=request + "\n", capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=_child_budget_s(), env=env)
    except subprocess.TimeoutExpired:
        return f"FAILED (timeout after {_child_budget_s():.0f}s): {name}", True

    for line in (proc.stdout or "").splitlines():
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            continue
        if resp.get("id") != 1:
            continue
        if "error" in resp:
            return resp["error"].get("message", f"unknown tool {name!r}"), True
        result = resp.get("result", {})
        content = result.get("content") or [{}]
        if result.get("isError"):
            # the child's verdict travels. This read the text and dropped `isError`, so the same refused
            # save was an error when sent directly and a SUCCESS when delegated, a path where a refusal
            # still arrived as a success.
            refused = (result.get("_meta") or {}).get(_REFUSED_META) is True
            marker = (RAN_AND_REFUSED if refused else RAN_AND_FAILED)
            _text = content[0].get("text", "")
            # the child's own account of the call; from a child that sent none, the first line of what it said.
            _said = _cause_said(result.get("_meta") or {}) or {"where": ANSWERED_BY_DELEGATE,
                                                               "why": _first_line(_masked(_text, name, args))}
            return _text, marker.because(cause=_said)
        return content[0].get("text", ""), False
    return f"unknown tool {name!r}", True


def _call_tool(root: Path, name: str, args: dict) -> tuple[str, bool]:
    """Dispatch one tool call → (text, is_error). Validation is explicit; a bad arg is an error, never a
    silently-defaulted write.
    """
    if name not in _DISPATCHABLE:
        return _delegate_call(root, name, args)

    if name == "engram_ask":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return "engram_ask requires a non-empty 'query' string", True
        k = args.get("k") if isinstance(args.get("k"), int) else None
        # Explicit `is True`: a truthy string like "false" must not attribute a pull. Validation is
        # this process's job (the docstring above), and a provenance claim is the last place to
        # accept a loose truthiness.
        kinds = args.get("kinds") or []
        if not isinstance(kinds, list) or not all(isinstance(x, str) and x.strip() for x in kinds):
            return "engram_ask: 'kinds' is a list of kind names, e.g. [\"infra\"]", True
        project = args.get("project") or ""
        if not isinstance(project, str):
            return "engram_ask: 'project' is one name, or here, box, all", True
        return _ask_text(root, query, k, args.get("from_advisor") is True,
                         args.get("text") is True,
                         session=str(args.get("session") or ""),
                         kinds=tuple(x.strip() for x in kinds), project=project.strip())

    if name in ("engram_work_claim", "engram_work_done"):
        # 🔑 The work ledger reaches every terminal now, not only ones with a shell. `work-done` is
        # the ONE moment the arc is asked for, so leaving it shell-only meant continuity
        # could not happen at all for an MCP-only host.
        _need = ("subsystem", "claim") if name.endswith("claim") else ("subsystem", "note")
        _missing = [k for k in _need if not str(args.get(k, "")).strip()]
        if _missing:
            return f"{name} needs: {', '.join(_missing)}", True
        _sub = ["work-claim", "--subsystem", str(args["subsystem"]), "--claim", str(args["claim"])] \
            if name.endswith("claim") else \
            ["work-done", "--subsystem", str(args["subsystem"]), "--note", str(args["note"])]
        if str(args.get("project", "")).strip():
            _sub += ["--project", str(args["project"])]
        return _run_installed(root, *_sub)

    if name == "engram_arc_so_far":
        argv = ["arc-so-far"]
        for _flag, _key in (("--did", "did"), ("--next", "next"),
                            ("--priority", "priority"), ("--priority-source", "priority_source"),
                            ("--tripwire", "tripwire"), ("--closes", "closes"),
                            ("--also", "also"), ("--avoid", "avoid"),
                            ("--confirm", "confirm"),
                            ("--session", "session"),
                            ("--project", "project")):
            if str(args.get(_key, "")).strip():
                argv += [_flag, str(args[_key])]
        return _run_installed(root, *argv)

    if name == "engram_save":
        from engram import schema
        kind, slots = args.get("kind"), args.get("slots")
        if kind in schema.TYPES and schema.get(kind).by_command:
            from engram import secrets_at_rest
            return f"engram_save: {secrets_at_rest.DOOR}", True
        if kind not in schema.authorable():
            return (f"engram_save: kind must be one of {list(schema.authorable())} — derived types "
                    f"(wiki/arc/session-brief) are rebuilt by the daemon and may not be authored"), True
        if not isinstance(slots, dict):
            return "engram_save requires 'slots' to be an object of the type's judgement fields", True
        # Reject UNKNOWN slot names against the schema's own property list. Without this a typo is
        # silently dropped by the renderer and the page is written missing a field the caller believed
        # it had supplied — a silent partial write, which is worse than a refusal.
        allowed = set(schema.mcp_input_schema(kind)["properties"])
        unknown = sorted(set(slots) - allowed)
        if unknown:
            return (f"engram_save {kind}: unknown slot(s) {unknown} — this type takes "
                    f"{sorted(allowed)}"), True
        argv = ["save", kind]
        for _slot, _value in slots.items():
            if str(_value).strip():
                argv += [f"--{_slot.replace('_', '-')}", str(_value)]
        if str(args.get("project", "")).strip():
            argv += ["--project", str(args["project"])]
        if str(args.get("context", "")).strip():
            argv += ["--context", str(args["context"])]
        if args.get("force"):
            argv.append("--force")
        return _run_installed(root, *argv)

    if name == "engram_extend":
        from engram import schema
        page, slots = str(args.get("page") or "").strip(), args.get("slots")
        if not page:
            return "engram_extend requires 'page': the name of the page to add to, or a fragment of it", True
        if not isinstance(slots, dict) or not any(str(v).strip() for v in slots.values()):
            return "engram_extend requires 'slots': an object of slot → the text to append, at least one not empty", True
        # A name no kind has is refused HERE, by name: the command would answer it with its whole usage text. A slot
        # of another kind goes through — the command knows the page's kind and lists the slots that page has.
        known = {s for k in schema.authorable() for s in schema.get(k).slot_names}
        unknown = sorted(set(slots) - known)
        if unknown:
            return f"engram_extend: no kind of page has slot(s) {unknown} — the slots are {sorted(known)}", True
        argv = ["extend", page]
        for _slot, _value in slots.items():
            if str(_value).strip():
                argv += [f"--{_slot.replace('_', '-')}", str(_value)]
        return _run_installed(root, *argv)             # the write is the command's, in a fresh process

    if name == "engram_stats":
        # Read-only, so there is nothing to validate and nothing to refuse. It answers from the ONE
        # derivation the CLI and the daemon op also use — three surfaces, one set of numbers.
        import json as _json

        from engram import stats as _stats
        data = _stats.collect(root)
        return (_json.dumps(data, indent=2) if args.get("json") else _stats.render(data)), False

    if name == "engram_idea":
        text = args.get("text")
        origin = args.get("origin")
        if not isinstance(text, str) or not text.strip():
            return "engram_idea requires a non-empty 'text' string", True
        if origin not in ("claude", "maker", "joint"):
            return ("engram_idea requires 'origin' to be one of claude|maker|joint — attribution is a "
                    "provenance claim and the server will not guess it"), True
        status = args.get("status") if args.get("status") in ("proposed", "implemented") else "proposed"
        project = args.get("project") if isinstance(args.get("project"), str) else None
        implements = args.get("implements") if isinstance(args.get("implements"), str) else None
        argv = ["idea", text, "--origin", origin, "--status", status]
        if project:
            argv += ["--project", project]
        if implements:
            argv += ["--implements", implements]
        return _run_installed(root, *argv)

    if name == "engram_judge":
        node, engram = args.get("node"), args.get("engram")
        verdict = (args.get("verdict") or "").strip().lower()
        if verdict not in ("confirmed", "denied"):
            return f"engram_judge requires 'verdict' in confirmed|denied, got {verdict!r}", True
        if not (isinstance(node, str) and node.strip() and isinstance(engram, str) and engram.strip()):
            return "engram_judge requires non-empty 'node' and 'engram'", True
        extra = ["--why", args["why"]] if args.get("why") else []
        return _run_installed(root, "judge", node, engram, verdict, "--by", "agent", *extra)
    if name == "engram_note":
        chain, text = args.get("chain"), args.get("text")
        if chain not in ("proc", "epi", "idea", "mile"):
            return f"engram_note requires 'chain' in proc|epi|idea|mile, got {chain!r}", True
        if not isinstance(text, str) or not text.strip():
            return "engram_note requires a non-empty 'text' string", True
        return _run_installed(root, "note", chain, text)

    if name == "engram_work_claim":
        subsystem, claim = args.get("subsystem"), args.get("claim")
        if not isinstance(subsystem, str) or not subsystem.strip():
            return "engram_work_claim requires a non-empty 'subsystem' string", True
        if not isinstance(claim, str) or not claim.strip():
            return ("engram_work_claim requires a non-empty 'claim' — one line, intent verb first "
                    "('editing: the observe path'). `work-auto` already records THAT you touched a "
                    "file; the claim is the WHY, and an empty one is the noise this tool exists to "
                    "avoid"), True
        argv = ["work-claim", "--subsystem", subsystem, "--claim", claim]
        if str(args.get("project", "")).strip():
            argv += ["--project", str(args["project"])]
        return _run_installed(root, *argv)

    if name == "engram_work_done":
        subsystem, note = args.get("subsystem"), args.get("note")
        if not isinstance(subsystem, str) or not subsystem.strip():
            return "engram_work_done requires a non-empty 'subsystem' string", True
        if not isinstance(note, str) or not note.strip():
            return ("engram_work_done requires a non-empty 'note' — the trace keeps every file and "
                    "command and keeps no WHY, and this line is quoted back to you verbatim in the "
                    "arc draft"), True
        argv = ["work-done", "--subsystem", subsystem, "--note", note]
        for key, flag in (("problem", "--problem"), ("ruled_out", "--ruled-out")):
            if isinstance(args.get(key), str) and args[key].strip():
                argv += [flag, args[key]]
        return _run_installed(root, *argv)

    return f"unknown tool {name!r}", True


def _bounded_call(root: Path, name: str, args: dict) -> tuple[str, object]:
    """`_call_tool`, but it ALWAYS returns within the budget — `A.2`."""
    import threading

    budget = _call_budget_s()
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["out"] = _call_tool(root, name, args)
        except BaseException as exc:                       # noqa: BLE001 — reported by the caller
            # silent-ok: a THREAD BOUNDARY, not a swallow — this worker cannot speak. The exception
            box["err"] = exc

    worker = threading.Thread(target=run, daemon=True, name=f"engram-mcp-{name}")
    worker.start()
    worker.join(budget)
    if worker.is_alive():
        return (f"FAILED (no answer within {budget:g}s): {name} exceeded this server's per-call "
                f"budget and was abandoned so the session keeps its other tools. Raise it with "
                f"{_BUDGET_ENV} only if your host waits longer than that — a late answer is the "
                f"same as none. Work that genuinely takes longer belongs on the daemon.",
                RAN_AND_FAILED)
    if "err" in box:
        exc = box["err"]
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise exc                                      # an operator stopping us is not a tool fault
        return (f"FAILED: {name} raised {type(exc).__name__}: {exc}", RAN_AND_FAILED.because(raised=exc))
    return box["out"]                                      # type: ignore[return-value]


def _diagnostic_mcp_served() -> None:
    """Stamp `~/.engram/run/mcp-served`, never fatally. Lazy import: `handle` is the hot path."""
    try:
        from engram import diagnostic as _diag
        _diag.mcp_served()
    except Exception:                              # silent-ok: a stamp may never break a tool reply
        pass


def handle(root: Path, msg: dict) -> dict | None:
    """One JSON-RPC message → its response (or None for a notification, which gets no reply)."""
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        return _result(mid, {
            "protocolVersion": PROTOCOL_VERSION,
            # `listChanged` is what gives a host a REASON to re-list. Without it our notification is
            # a message nobody subscribed to, and the roster stays frozen for the session's life.
            "capabilities": {"tools": {"listChanged": True}},
            "serverInfo": {"name": "engram", "version": _server_version()},
        })
    if method == "tools/list":
        return _result(mid, {"tools": _installed_roster(root)})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            # Only a name we do not remember costs a subprocess — which is exactly the tool that
            # shipped after we started. The common path stays at one child per call.
            if name not in {t["name"] for t in _installed_roster(root)}:
                return _error(mid, -32602, f"unknown tool {name!r}")
        import time as _time
        _t0 = _time.monotonic()
        _args = params.get("arguments") or {}
        text, is_error = _bounded_call(root, name, params.get("arguments") or {})
        _record_call(root, name, _time.monotonic() - _t0, is_error, text, _args)   # what the caller met is counted
        if isinstance(is_error, _RanAndFailed):
            # the tool RAN and the work failed — the model must READ this, so it rides a
            # result with `isError`, not a protocol error about a request that was in fact valid.
            payload: dict = {"content": [{"type": "text", "text": text}], "isError": True}
            import os
            if os.environ.get(_DELEGATED_ENV):                  # only to the parent that will count this call
                payload["_meta"] = {_CAUSE_META: _cause(str(name), _args, text, is_error)}
                if is_error.refused:
                    payload["_meta"][_REFUSED_META] = True
            return _result(mid, payload)
        if is_error:
            return _error(mid, -32602, text)
        note = _staleness_note(root)
        if note:
            text = f"{text}\n\n{note}"
        # `A.3` — record that this server ANSWERED. The session-start readiness line reads this
        # instead of asking `claude mcp list` (60 s on a hook) or trusting "registered", which
        # `doctor` reported as `connected` about a server whose every tool was already dead.
        _diagnostic_mcp_served()
        return _result(mid, {"content": [{"type": "text", "text": text}], "isError": False})
    if method == "ping":
        return _result(mid, {})
    if mid is None:
        return None  # a notification (e.g. notifications/initialized) — no response by protocol
    return _error(mid, -32601, f"method not found: {method}")


def serve(root: Path, stdin: IO[str], stdout: IO[str]) -> None:
    """The stdio loop: read one JSON-RPC message per line, dispatch, write one response per line."""
    notified_for: str | None = None
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle(root, msg)
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
        current = _build_identity()
        if current != _STARTED_WITH and current != notified_for:
            stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}) + "\n")
            notified_for = current
        # An unsolicited push is worthless sitting in a buffer: the host is not waiting on a reply to
        # it, so nothing else will force the flush. Guarded — a StringIO in a test has no flush().
        if hasattr(stdout, "flush"):
            stdout.flush()
            stdout.flush()
