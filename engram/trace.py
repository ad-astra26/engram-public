"""THE SESSION TRACE — what happened this session, built from the hooks we already receive."""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, NamedTuple

from engram import naming, paths
from engram import jsonl

#: One file per session, under the private home. `sessions/` rather than the home root because these
#: are numerous and short-lived, and a directory is what makes "delete the whole session's material"
#: a single obvious operation.
DIRNAME = "sessions"


def trace_dir() -> Path:
    return paths.private_home() / DIRNAME


def path_for(session_id: str) -> Path:
    """The trace file for a session."""
    if not (session_id or "").strip():
        raise ValueError("a trace path needs a session id — an empty one would be a shared bucket")
    return trace_dir() / f"{naming.slug(session_id, fallback='unnamed')}.jsonl"


#: The turn kinds a transcript is made of. Named here, in the CORE, because the vocabulary belongs
#: on our side of the adapter boundary: a terminal supplies turns however it can, and the core never
#: learns which terminal it was talking to.
USER = "user"
ASSISTANT = "assistant"
TOOL = "tool"

POSITIONS = "transcripts"

TURNS = (USER, ASSISTANT, TOOL)


def append_turn(session_id: str, role: str, text: str, **fields) -> bool:
    """Record ONE turn of the session, whole."""
    return append(session_id, role, {"text": text, **fields})


#: The value in a command that hands a secret over the wrong way. It is refused, and the command is recorded.
_WORD = r"""(?:'[^']*'|"(?:[^"\\]|\\.)*"|[^\s'"]+)"""
_SAVED_ON_A_COMMAND_LINE = re.compile(
    r"(\bengram\s[^\n]{0,80}?\b(?:save\s+secret|extend)\b[^\n]{0,2000}?--value[=\s]+)" + _WORD)
_ADDED_ON_A_COMMAND_LINE = re.compile(r"(\bengram\s[^\n]{0,80}?\bsecret\s+add\s+)([^\n]+)")
#: `secret add` as it is meant: a name, what it takes beside it, and where the value comes from. Any other word may be one.
_ADDED_RIGHT = re.compile(r"[\w.-]+(?:\s+--(?:about|project)[=\s]+" + _WORD + r"|\s+--replace|\s*<\s*[^\s<]+)*\s*(?:(?:&&|\|\||;|\||#|2?>).*)?")


def _without_a_typed_secret(command: str) -> str:
    command = _SAVED_ON_A_COMMAND_LINE.sub(r"\1[REDACTED:refused-secret]", command)
    return _ADDED_ON_A_COMMAND_LINE.sub(
        lambda m: m[0] if _ADDED_RIGHT.fullmatch(m[2]) else m[1] + "[REDACTED:refused-secret]", command)


def _scrub(value):
    """Redact recursively, through the ONE scrubber (`secrets.redact`)."""
    from engram import secrets as _secrets
    if isinstance(value, str):
        text, _findings = _secrets.redact(value)
        return text
    if isinstance(value, dict):
        if value.get("kind") == "secret" and "slots" in value:
            value = {**value, "slots": "[REDACTED:refused-secret]"}   # an agent's call, refused, whatever its slots are named
        elif isinstance(value.get("slots"), dict) and "value" in value["slots"]:      # `engram_extend`: only a secret has that slot
            value = {**value, "slots": {**value["slots"], "value": "[REDACTED:refused-secret]"}}
        if isinstance(value.get("command"), str) and "engram" in value["command"]:
            value = {**value, "command": _without_a_typed_secret(value["command"])}
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


#: How a LOST append names its subject. ONE home for the format: `append` composes it and
#: `sessions_that_lost_lines` parses it back, so `quality` never re-guesses the shape of a message
#: written here. A second parser is the two-homes defect this codebase keeps deleting.
_LOST_APPEND = "appending {event} for session {session_id}"
_LOST_APPEND_RE = re.compile(r"^appending (?P<event>\S+) for session (?P<session_id>\S+)$")


def sessions_that_lost_lines(rows) -> dict[str, int]:
    """Sessions named by swallowed trace-append failures, and how many lines each lost."""
    lost: dict[str, int] = {}
    for row in rows:
        m = _LOST_APPEND_RE.match(str(row.get("what", "")))
        if m:
            lost[m.group("session_id")] = lost.get(m.group("session_id"), 0) + 1
    return lost


def append(session_id: str, event: str, payload: dict | None = None) -> bool:
    """Append one event, WHOLE. Returns whether it landed — **never raises**."""
    if not (session_id or "").strip():
        from engram import logs as _logs
        _logs.swallowed("trace", f"appending {event}",
                        ValueError("refusing an event with no session id: it would land in a SHARED "
                                   "`unknown` trace and digest into a page asserting a record it "
                                   "does not hold"), advisory=True)
        return False
    try:
        line = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "event": event,
                           "payload": _scrub(payload or {})},
                          ensure_ascii=False)
        d = trace_dir()
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.append_line(path_for(session_id), line)
        return True
    except Exception as exc:
        # the id is in hand at the moment it is lost, and the message is the only place an
        # operator will ever see it — `advisory=False` because a lost trace line is DURABLE loss, not
        # a degraded advisory path, and `doctor`'s sweep only reads ERROR.
        from engram import logs as _logs
        _logs.swallowed("trace", _LOST_APPEND.format(event=event, session_id=session_id), exc,
                        advisory=False)
        return False


def rows(session_id: str, *, strict: bool = False) -> Iterator[dict]:
    """Every event, in order, ONE at a time: the reader of a whole record that never holds it."""
    if not (session_id or "").strip():
        return                        # an empty query has an honest answer; see `path_for`
    p = path_for(session_id)
    if not p.exists():
        return
    try:
        with p.open("rb") as fh:
            for block in _blocks(fh, torn=True):
                yield from _parse_lines(block.decode("utf-8", "replace"))
    except OSError as exc:
        if strict:
            raise
        from engram import logs as _logs
        _logs.swallowed("trace", "reading the session trace", exc)


def _blocks(fh, *, torn: bool = False) -> Iterator[bytes]:
    """An open record as blocks of COMPLETE lines, about `_TAIL_CHUNK` each: the one place its file is read
    from, shared by `rows` and `_each_from`. A multi-byte character cannot straddle a newline, so each
    block decodes exactly. `torn`: a last line with no newline yet is yielded too.
    """
    buf = b""
    while True:
        chunk = fh.read(_TAIL_CHUNK)
        if not chunk:
            break
        buf += chunk
        k = buf.rfind(b"\n") + 1
        if k:
            yield buf[:k]
            buf = buf[k:]
    if torn and buf:
        yield buf


def _parse_lines(text: str) -> Iterator[dict]:
    """THE LINE RULE — blanks skipped, whatever `json.loads` refuses skipped, non-dict rows skipped. `rows`
    (the whole file) and `recorded`'s cursored tail both parse through here, so *what the trace
    contains* has ONE definition however much of the file is read.
    """
    for raw in jsonl.lines(text):                     # the trace is written `ensure_ascii=False`
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def read(session_id: str) -> list[dict]:
    """Every event of a record, HELD: a test's reader. 🚨 No product line may call it: a record grows with
    its session, and the product iterates `rows` or `each_from`.
    """
    return list(rows(session_id))


class Recorded(NamedTuple):
    """What the trace ALREADY holds, as the `Stop` hook's harvest needs it."""

    #: `tool_use_id`s that already carry a vendor verdict — the dedupe for `outcome` records.
    outcomes: frozenset
    #: `tool_use_id`s of calls already recorded as `TOOL` events, so recovering a failed call from the
    #: transcript never writes one twice.
    tools: frozenset
    #: the SOURCE of every captured turn (`<record uuid>#<block>`), so a capture pass re-run after a
    #: kill appends no turn twice. Identity is the record, never the text: a sentence said twice is two turns.
    turns: frozenset = frozenset()


#: Where `recorded`'s cursors live: a SUBDIRECTORY of the trace dir, because every enumerator of that dir
#: (`trace.maintain`, `lanes.fast_cycle`, `patterns.miners`) globs `*.jsonl` non-recursively.
CURSORS = "cursors"


def cursor_path_for(session_id: str) -> Path:
    """`<trace dir>/cursors/<trace stem>.json` — how far `recorded` has read this session's trace, and what
    it found there. Keyed by the trace's own stem, so it dies on the same verdict (`delete`).
    """
    return trace_dir() / CURSORS / f"{path_for(session_id).stem}.json"


def mining_summary_path_for(session_id: str) -> Path:
    """`<trace dir>/cursors/<trace stem>.mine.json` — `commands.fold_outcomes`'s per-session summary."""
    return trace_dir() / CURSORS / f"{path_for(session_id).stem}.mine.json"


def steps_path_for(session_id: str) -> Path:
    """`<trace dir>/cursors/<trace stem>.steps.json` — the pattern miners' per-trace summary. Beside the
    other cursors, and dropped with the trace by `delete`.
    """
    return trace_dir() / CURSORS / f"{path_for(session_id).stem}.steps.json"


def render_state_path_for(session_id: str) -> Path:
    """`<trace dir>/cursors/<trace stem>.render.json` — what the last checkpoint render read and wrote, so
    the next one can append. Beside the other cursors, and dropped with the trace by `delete`.
    """
    return trace_dir() / CURSORS / f"{path_for(session_id).stem}.render.json"


#: How much of a trace `_each_from` decodes at a time — never the whole tail as one string.
_TAIL_CHUNK = 1 << 20


def _each_from(p: Path, offset: int, fn) -> "int | None":
    """Feed `fn` every row in the trace's COMPLETE lines from byte `offset`, one at a time, and return the
    byte they end at — the ONE offset reader (`recorded`, `each_from`). `None` = the offset cannot be
    trusted, or the file cannot be read.
    """
    if offset < 0:
        return None
    try:
        with p.open("rb") as fh:
            if offset > 0:
                fh.seek(offset - 1)
                if fh.read(1) != b"\n":
                    return None
            fh.seek(offset)
            end = offset
            for block in _blocks(fh):
                for row in _parse_lines(block.decode("utf-8", "replace")):
                    fn(row)
                end += len(block)
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("trace", "reading the session trace", exc)
        return None
    return end


def each_from(session_id: str, offset: int, fn) -> "int | None":
    """`_each_from` for a session: feed `fn` each row from byte `offset`, return the end byte. A trace that
    does not exist holds nothing, at offset 0; `None` = the offset cannot be trusted, read from 0.
    """
    if not (session_id or "").strip():
        return 0
    p = path_for(session_id)
    if not p.exists():
        return 0 if offset == 0 else None
    return _each_from(p, offset, fn)


def _fold(rows, outcomes: set, tools: set, turns: set) -> None:
    """`recorded`'s projection of rows — ONE definition, applied to a whole trace or to a tail of it."""
    for row in rows:
        event = row.get("event")
        if event in (ASSISTANT, USER):
            src = (row.get("payload") or {}).get("src")
            if src:
                turns.add(src)
            continue
        if event not in ("outcome", TOOL):
            continue
        payload = row.get("payload") or {}
        if event == "outcome":
            outcomes.add(payload.get("tool_use_id"))
        elif payload.get("tool_use_id"):
            tools.add(payload["tool_use_id"])
        elif payload.get("src"):
            turns.add(payload["src"])                   # a call with no id of its own is known by its capture's


def recorded(session_id: str) -> Recorded:
    """The facts the `Stop` hook's harvest needs about the trace — reading only what is NEW."""
    outcomes: set = set()
    tools: set = set()
    if not (session_id or "").strip():
        return Recorded(frozenset(), frozenset(), frozenset())
    p = path_for(session_id)
    if not p.exists():
        return Recorded(frozenset(), frozenset(), frozenset())
    cur = cursor_path_for(session_id)
    offset = 0
    try:
        doc = json.loads(cur.read_text(encoding="utf-8"))
        offset = int(doc["offset"])
        start_outcomes, start_tools = set(doc["outcomes"]), set(doc["tools"])
        start_turns = set(doc["turns"])       # a cursor written before `turns` existed is not trusted
    except (OSError, ValueError, KeyError, TypeError):
        offset, start_outcomes, start_tools, start_turns = 0, set(), set(), set()   # silent-ok: no cursor, or one we cannot trust — read it all
    outcomes, tools, turns = start_outcomes, start_tools, start_turns
    end = _each_from(p, offset, lambda row: _fold((row,), outcomes, tools, turns))
    if end is None and offset:
        outcomes, tools, turns = set(), set(), set()            # the cursor is not on this file's line boundary
        end = _each_from(p, 0, lambda row: _fold((row,), outcomes, tools, turns))
    if end is None:
        return Recorded(frozenset(), frozenset(), frozenset())
    try:
        cur.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.atomic_write(cur, json.dumps({"offset": end, "outcomes": sorted(outcomes, key=str),
                                                    "tools": sorted(tools), "turns": sorted(turns)}), private=True)
    except OSError as exc:                             # a cursor we cannot write costs the next read, never an answer
        from engram import logs as _logs
        _logs.swallowed("trace", "writing the trace cursor", exc, advisory=True)
    return Recorded(frozenset(outcomes), frozenset(tools), frozenset(turns))


# ── THE CONSUMED POSITION OF A HOST TRANSCRIPT — one per FILE ─────────────────────────────

def _position_path(transcript) -> Path:
    import hashlib
    key = hashlib.sha256(str(Path(transcript).resolve()).encode("utf-8")).hexdigest()[:16]
    return trace_dir() / POSITIONS / f"{key}.json"


def position(transcript) -> "int | None":
    """Bytes of `transcript` already captured — by ANY session — or `None` when no capture has seen it."""
    p = _position_path(transcript)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None                       # silent-ok: no position IS the answer "never captured here"
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("trace", "reading a transcript position", exc, advisory=True)
        return None
    try:
        return max(0, int(json.loads(raw)["bytes"]))
    except (ValueError, KeyError, TypeError) as exc:
        from engram import logs as _logs
        _logs.swallowed("trace", "parsing a transcript position", exc, advisory=True)
        return None


def set_position(transcript, n: int) -> None:
    """Record that `transcript` is captured up to byte `n`. Call it only AFTER the turns are appended: a
    position behind the truth re-reads, one ahead of it loses turns forever.
    """
    p = _position_path(transcript)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.atomic_write(p, json.dumps({"path": str(Path(transcript).resolve()), "bytes": int(n)}), private=True)


@contextmanager
def holding(transcript) -> Iterator[bool]:
    """Take this transcript's capture lock WITHOUT waiting. Yields whether we hold it."""
    from engram.chain import _try_lock, _unlock
    p = _position_path(transcript).with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with paths.open_private_append(p) as lf:
        mine = _try_lock(lf)
        try:
            yield mine
        finally:
            if mine:
                _unlock(lf)


def _pending_path(transcript) -> Path:
    return _position_path(transcript).with_suffix(".pending")


def mark_pending(transcript) -> None:
    """A capture was REFUSED this transcript's lock — leave a note for the holder."""
    p = _pending_path(transcript)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.atomic_write(p, "1", private=True)


def take_pending(transcript) -> bool:
    """Clear the note; `True` if one was there. The holder clears it BEFORE each pass, so a refusal that
    lands during the pass is seen after it.
    """
    try:
        _pending_path(transcript).unlink()
        return True
    except FileNotFoundError:
        return False                                   # silent-ok: no note is the ordinary case


def is_pending(transcript) -> bool:
    return _pending_path(transcript).exists()


def delete(session_id: str) -> bool:
    """Drop the session's working material. Idempotent — a missing file is success, not an error."""
    try:
        path_for(session_id).unlink(missing_ok=True)
        cursor_path_for(session_id).unlink(missing_ok=True)      # the cursor dies with its trace
        mining_summary_path_for(session_id).unlink(missing_ok=True)   # so does the mining summary
        render_state_path_for(session_id).unlink(missing_ok=True)     # and the checkpoint's render state
        steps_path_for(session_id).unlink(missing_ok=True)            # and the pattern miners' summary
        return True
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("trace", "deleting the session trace", exc)
        return False


# ── THE TRACE'S LIFETIME ───────────────────────────────────────────────────────────────

TRACE_ORPHAN_GRACE_H = 48


def _has_turns(path) -> bool:
    """Does this trace hold ANY turn the page writer renders (`TURNS`)? Read line by line, stopping at the
    first: a trace with one turn is a session that said something.
    """
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    if json.loads(raw).get("event") in TURNS:
                        return True
                except ValueError:
                    continue                    # silent-ok: a torn line is not a turn; the next one is read
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("trace", f"reading {path} for turns", exc, advisory=False)
        return True                             # cannot tell ⇒ keep it, the safe direction
    return False


def maintain(root: "Path", *, orphan_grace_h: float = TRACE_ORPHAN_GRACE_H) -> dict:
    """Sweep every trace that can no longer become knowledge, or already has. Returns what it did."""
    import re
    import time
    from engram import logs as _logs
    from engram import session as _session
    from engram.chain import Chain
    from engram.store import Store

    out = {"swept": 0, "bytes": 0, "kept_live": 0, "kept_recoverable": 0}
    d = trace_dir()
    if not d.exists():
        return out
    store = Store(root)
    try:
        records = list(_session.sessions_from(Chain(store.chain_path("session"))))
        live, _dead = _session.split_by_liveness(root, [s for s in records if s.end is None])
    except Exception as exc:                   # a maintenance sweep may never take the tick down
        _logs.swallowed("trace", "reading the session chain for the trace sweep", exc,
                        advisory=False)
        return out
    _cont_chain = Chain(store.chain_path("session"))   # the session chain, read once for the sweep
    by_key: dict[str, list] = {}
    for s in records:
        for key in {s.id, getattr(s, "alias", "")} - {""}:
            by_key.setdefault(key, []).append(s)
    from engram import digest as _digest
    captured = _digest.captured_sessions(store)
    cutoff = time.time() - orphan_grace_h * 3600.0

    def _is_captured(s) -> bool:
        """A page names THIS session only by its OWN id. 🚨 The host alias is shared by every engram session of
        one resumed Claude conversation, so a page stamped with it licensed deleting its siblings' traces —
        sessions that were then never paged at all.
        """
        return s.id in captured

    for p in sorted(d.glob("*.jsonl")):
        key = p.stem
        owners = by_key.get(key, [])
        if any(s.id in live for s in owners):
            out["kept_live"] += 1
            continue
        if owners and any(_session.continues_on(root, _cont_chain, s) for s in owners):
            out["kept_recoverable"] += 1
            continue
        if owners and all(_is_captured(s) for s in owners) or (not owners and key in captured):
            reason = "captured"                # every session sharing this file is on a page by its OWN id
        elif _has_turns(p):
            # a trace that holds a TURN and no page naming its session is never
            # swept — `unrecoverable` (a "small" session) and `unreachable` (unknown to the chain) both deleted sessions
            # that said something and were never paged (a 440,755-byte trace among them). Catch-up owes it a page.
            out["kept_recoverable"] += 1
            continue
        elif not owners:
            try:
                if p.stat().st_mtime > cutoff:
                    out["kept_recoverable"] += 1
                    continue                   # too young to call orphaned
            except OSError:
                continue
            reason = "unreachable"
        elif all(_session.is_over(root, s) for s in owners):
            # every owner is over and the trace holds NO turn (`_has_turns` above) — nothing to lose, and kept it
            # would be re-read by every fast-lane cycle. Substance never decides this any more.
            reason = "empty"
        else:
            out["kept_recoverable"] += 1
            continue                           # at least one owner still needs it — catchup's input
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        if delete(key):
            out["swept"] += 1
            out["bytes"] += size
            _logs.get("trace").info("swept the %s trace for %s (%d bytes)", reason, key[:12], size)
    return out
