"""Terminal adapters — the ONLY place a coding terminal's wire format is known."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from engram import schema
from engram.advise import core
from engram.advise.core import Card
from engram import jsonl

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AdviseRequest:
    """A terminal-neutral advice request: the text to match, and the situation it arose in."""

    context: str
    project: str | None = None
    cwd: str | None = None
    session_id: str | None = None
    checkpoint: str = schema.PROMPT
    raw_command: bool = False
    #: the remote hosts the tool call addresses (`ssh <host>`, `scp … <host>:`), read off the payload by the
    #: adapter (it alone knows where the command is); a `host:<name>` page is in scope only when its host is here.
    hosts: frozenset = frozenset()
    event: str = ""
    output: str = ""
    failed: bool = False
    said: str = ""
    #: the call's own DESCRIPTION: the one account of intent always present at hook time (the text written
    #: before the call can still be missing from the transcript when the hook fires).
    description: str = ""


#: a transcript as BLOCKS, in order, the shape `words_about_call` reads. Any terminal's adapter, and the
#: episode instrument, build it from their own records.
BLOCK_PROMPT, BLOCK_TEXT, BLOCK_CALL, BLOCK_RESULT = "prompt", "text", "call", "result"


def words_about_call(blocks: list[tuple[str, str]], limit: int = 1500) -> str:
    """The agent's words about the CURRENT call — the text since the previous call, its result, or the
    prompt.
    """
    out: list[str] = []
    seen_current = False
    for kind, text in reversed(blocks):
        if kind == BLOCK_CALL and not seen_current:
            seen_current = True
            continue
        if kind in (BLOCK_CALL, BLOCK_RESULT, BLOCK_PROMPT):
            if seen_current or kind == BLOCK_PROMPT:
                break
            continue
        if kind == BLOCK_TEXT and seen_current:
            out.append(text)
    return " ".join(reversed(out))[-limit:]


#: What `intent_signal` reports for a transcript record: the agent's own text, or a
#: genuine user prompt — the turn changed, so text before it belongs to another turn.
INTENT_TEXT = "text"
INTENT_PROMPT = "prompt"


class TerminalAdapter:
    """One coding terminal's wire format. Subclasses own parsing and rendering, nothing else."""

    #: `--terminal <name>` selects this adapter.
    name = "abstract"

    PULL = "`engram ask '{name}' --from-advisor`"

    MACHINE_TURN_PREFIXES: tuple[str, ...] = ()

    #: 🔧 a WHOLE user turn this terminal writes as one bare token, matched against the entire stripped
    #: turn, never a prefix. Wire format, so it lives here. The base declares none.
    MACHINE_TURN_WHOLE: "re.Pattern[str] | None" = None

    #: 🔧 this terminal's NAME for engram's own marking tools, as a tool turn's header records it,
    #: mapped to the marker kind (`done` / `save`). Wire format, so it lives here. The base declares none: a
    #: terminal nobody described has no marks and every candidate goes to the drafter.
    MARKER_TOOLS: dict[str, str] = {}

    COMPACTION_EVENT: str | None = None

    def compaction_event(self) -> str | None:
        """The event fired before this terminal compacts, or `None` — it has none, or cannot say."""
        return self.COMPACTION_EVENT

    def is_machine_turn(self, text: str) -> bool:
        """Did the HARNESS write this user-role turn, not a person or an agent giving an instruction?"""
        s = (text or "").strip()
        return ((bool(self.MACHINE_TURN_PREFIXES) and s.startswith(self.MACHINE_TURN_PREFIXES))
                or (self.MACHINE_TURN_WHOLE is not None and self.MACHINE_TURN_WHOLE.fullmatch(s) is not None))

    #: the commands a person types that this terminal runs ITSELF, sending nothing to the model. Empty for
    #: a terminal we cannot speak for: then no typed line is ever called local, and a session is never excused by one.
    LOCAL_COMMANDS: frozenset = frozenset()

    def runs_locally(self, typed: str) -> bool:
        """Is this typed line a command the terminal runs itself — nothing was sent to the model by it?"""
        words = (typed or "").split()
        return bool(words) and words[0] in self.LOCAL_COMMANDS

    def parse(self, raw: str) -> AdviseRequest:
        raise NotImplementedError

    def intent_signal(self, record: dict) -> tuple[str, str] | None:
        """What one transcript record says about the agent's intent: `(INTENT_TEXT, text)`, `(INTENT_PROMPT,
        "")`, or `None` for anything else. The base cannot read any vendor's records, so it says nothing —
        never another vendor's shape.
        """
        return None

    def emit(self, card: Card | None, checkpoint: str | None = None) -> str:
        """Render a card for injection at `checkpoint`. **Silence must be the empty string** — an advisor with
        nothing to say injects nothing at all, never a "no results" line (that is noise too).
        """
        raise NotImplementedError

    def emit_said(self, notes: list[str], card: Card | None, checkpoint: str | None, event: str = "") -> str:
        """EVERYTHING one hook run says at `checkpoint` — its notices, then its card — as ONE delivery. `event`
        is the terminal's own name for the run, when it reported one: the shape follows IT.
        """
        return "\n".join([*(n for n in notes if n), *([card.render(self.PULL)] if card is not None else [])])

    def reaches_model(self, event: str, checkpoint: str | None) -> bool:
        """Can anything said in THIS run reach the model? (a thing is told only where it is delivered.) Base:
        this terminal declares no event that cannot, so yes.
        """
        return True

    def import_transcript(self, transcript, start: int = 0, end: int | None = None) -> list[dict]:
        """A HISTORICAL transcript in the core's turn vocabulary. `[]` = this terminal cannot say."""
        return []

    def admits(self, record) -> bool:
        """Is this transcript RECORD part of the conversation? The base admits nothing, for the reason
        `import_transcript` returns `[]`: a terminal whose record shape we do not know must not inherit
        another vendor's.
        """
        return False

    def model_spoke(self, record) -> bool:
        """Is this transcript RECORD a message of the model in the main conversation? A terminal asks the model
        again only after the hooks of the calls it just ran have ended, so a tool result with such a record
        after it has no hook of its own still running. The base says no: an unknown terminal never has a
        call rebuilt on that ground.
        """
        return False

    def transcript_for(self, alias: str):
        """The host's transcript file for a session's host id, or `None`. `None` = this terminal keeps no file
        for it, or it is gone; a caller must then say it CANNOT check, never guess.
        """
        return None

    def transcript_place(self) -> str:
        """Where a reader puts a session's transcript BACK so `transcript_for` finds it, with `<terminal id>`
        standing for the session's own id — or `""` when this terminal keeps no transcript file.
        """
        return ""

    def prompt_history(self):
        """Every prompt this terminal logged, as `{session, project, at, text}`; nothing when it keeps no log."""
        return iter(())

    def complete_end(self, transcript, start: int = 0) -> int:
        """The byte offset just past the last COMPLETE record at or after `start`."""
        return start

    def command_outcomes_since(self, session_id: str, start: int = 0, waiting: "dict | None" = None,
                               max_bytes: "int | None" = None):
        """`(pairs, end, waiting)` for the transcript bytes from `start`. `None` = this terminal cannot say.
        `max_bytes` ends the read at the first record boundary that many bytes on.
        """
        return None

    def command_outcomes(self, session_id: str) -> list[tuple[str, bool]] | None:
        """`(command, failed)` for this session, in order. `None` = this terminal cannot say."""
        return None

    def supplies_command_outcomes(self) -> bool:
        """CAN this terminal supply the failure bit at all? A capability, not a session lookup."""
        return False


    def host_session_id(self, payload: dict) -> str:
        """The HOST's own id for this session, off its hook payload — `""` when it names none."""
        return ""

    def emit_alert(self, user_text: str, model_text: str, event: str) -> str:
        """ONE hook output that tells the PERSON `user_text` and hands the MODEL `model_text`."""
        return model_text

    def owner_binding(self) -> tuple[int, int] | None:
        """`(owner_pid, owner_started)` for the terminal process that owns this session — RECORDING."""
        return None

    def owner_candidates(self) -> list[tuple[int, int]]:
        """`(pid, started_at)`, **nearest ancestor first**, for THIS process — RESOLVING."""
        return []

    def owner_alive(self, binding) -> bool | None:
        """Is this session's recorded owner STILL RUNNING? `None` = this terminal cannot tell."""
        return None


class ClaudeCodeAdapter(TerminalAdapter):
    """Claude Code: hook payload as JSON on stdin; injected context is whatever the hook prints."""

    name = "claude-code"
    COMPACTION_EVENT = "PreCompact"

    MACHINE_TURN_PREFIXES = ("<task-notification", "[SYSTEM NOTIFICATION", "<system-reminder", "<command-name",
                             "<command-message", "<local-command-", "Caveat:", "Stop hook feedback",
                             "Stop hook error", "PreToolUse", "PostToolUse")

    #: a slash command, as a discussion page renders it: the bare `/compact`, not the `<command-name>`
    #: wrapper the prefixes above were built from (3 of the 68 offered rows in `4def1a1f`'s labels opened on one).
    #: ONE token, the whole turn: `/srv/x/y.py is broken` or `/model opus` is a person and stays one.
    MACHINE_TURN_WHOLE = re.compile(r"/[A-Za-z][\w:-]*")

    LOCAL_COMMANDS = frozenset({"/exit", "/quit", "/clear", "/resume", "/model"})

    #: Claude Code names an MCP tool `mcp__<server>__<tool>`.
    MARKER_TOOLS = {"mcp__engram__engram_work_done": "done", "mcp__engram__engram_save": "save"}

    PULL = "`engram_ask(query='{name}', from_advisor=true)`"

    def parse(self, raw: str) -> AdviseRequest:
        try:
            payload = json.loads(raw or "{}")
        except (json.JSONDecodeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}

        if payload.get("hook_event_name") in self.FAILURE_EVENTS and payload.get("tool_name") == "Bash":
            return self._failure_request(payload)
        context = payload.get("prompt") or ""
        checkpoint = schema.PROMPT
        is_raw_command = False
        if not context:
            # PreToolUse: the interesting text is the tool's own input — e.g. a Grep pattern.
            tool_input = payload.get("tool_input")
            if isinstance(tool_input, dict):
                context = tool_input.get("pattern") or tool_input.get("query") or ""
                if not context:
                    command = str(tool_input.get("command") or "")
                    terms = core.search_terms(command)
                    is_raw_command = not terms
                    from engram.keys import command_operation as _ops
                    ops = " ".join(sorted(_ops(command)))
                    context = f"{terms} {ops}".strip() if terms else ops
                if not context:
                    from engram.keys import edit_operation as _edits
                    _path = str(tool_input.get("file_path")
                                or tool_input.get("notebook_path") or "")
                    _texts = [str(tool_input.get(key) or "")
                              for key in ("old_string", "new_string", "content", "new_source")]
                    for _e in tool_input.get("edits") or []:
                        if isinstance(_e, dict):
                            _texts += [str(_e.get("old_string") or ""),
                                       str(_e.get("new_string") or "")]
                    context = " ".join(sorted(_edits(_path, *_texts)))
                if context or payload.get("tool_name"):
                    edit_tools = {"Edit", "Write", "MultiEdit", "NotebookEdit", "Update"}
                    _tool = payload.get("tool_name")
                    checkpoint = (schema.PRE_EDIT if _tool in edit_tools
                                  else schema.PRE_READ if _tool == "Read"
                                  else schema.PRE_BASH)

        cwd = payload.get("cwd")
        _ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        from engram.keys import addressed_hosts as _hosts
        hosts = frozenset(_hosts(str(_ti.get("command") or ""))) if _ti.get("command") else frozenset()
        return AdviseRequest(
            context=str(context),
            raw_command=bool(is_raw_command),
            cwd=cwd,          # the core resolves it — see `AdviseRequest.cwd`
            session_id=self.host_session_id(payload),
            checkpoint=checkpoint,
            hosts=hosts,
            event=str(payload.get("hook_event_name") or ""),
        )

    #: the events after a command ran. `PostToolUse` fires when the call "succeeded" (a pipe can hide
    #: the exit: 53 of 5,267 results carried `is_error`), `PostToolUseFailure` when the terminal said it failed.
    FAILURE_EVENTS = ("PostToolUse", "PostToolUseFailure")

    def _failure_request(self, payload: dict) -> AdviseRequest:
        """The moment after a shell command — `schema.POST_FAIL`."""
        event = str(payload.get("hook_event_name"))
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        command = str(tool_input.get("command") or "")
        if event == "PostToolUseFailure":
            output, failed = str(payload.get("error") or ""), True
        else:
            resp = payload.get("tool_response")
            output = (f"{resp.get('stdout') or ''}\n{resp.get('stderr') or ''}" if isinstance(resp, dict)
                      else str(resp or ""))
            failed = False
        from engram.keys import addressed_hosts as _hosts
        return AdviseRequest(context=command, cwd=payload.get("cwd"), session_id=self.host_session_id(payload),
                             checkpoint=schema.POST_FAIL, raw_command=True, hosts=frozenset(_hosts(command)),
                             event=event, output=output, failed=failed,
                             said=self._last_words(payload.get("transcript_path")),
                             description=str(tool_input.get("description") or ""))

    TURN_RECORDS = frozenset({"user", "assistant", "attachment"})
    #: …and the rest of that survey: bookkeeping, deliberately not the conversation, so excluded QUIETLY. A type in
    #: neither set is excluded too, and SAID once per process — the next new type is visible, never silently a turn.
    NON_TURN_RECORDS = frozenset({"api-request-blob", "api-request", "api-request-shape", "queue-operation", "system",
                                  "last-prompt", "mode", "permission-mode", "atis-latch", "ai-title", "custom-title",
                                  "agent-name", "frame-link", "artifact-autoreact-ledger", "artifact-comment-monitor",
                                  "cost-state", "continued-in",
                                  "call-started", "session-owner", "api-request-route", "data-flow-records",
                                  "tools-used"})
    _unknown_said: set = set()

    def admits(self, record) -> bool:
        """The ONE test of whether a Claude Code record is the conversation, by its `type`."""
        kind = record.get("type") if isinstance(record, dict) else None
        if kind in self.TURN_RECORDS:
            return True
        if kind not in self.NON_TURN_RECORDS and kind not in self._unknown_said:
            self._unknown_said.add(kind)
            log.warning("transcript record type %r is not a known Claude Code record type — excluded from every "
                        "reader; if it carries the conversation, add it to ClaudeCodeAdapter.TURN_RECORDS", kind)
        return False

    def model_spoke(self, record) -> bool:
        """An `assistant` record of the conversation itself; a subagent's messages kept in the same file
        (`isSidechain`) are another loop and say nothing about the main loop's hooks.
        """
        return isinstance(record, dict) and record.get("type") == "assistant" and not record.get("isSidechain")

    def records(self, lines) -> list[dict]:
        """Transcript LINES → the records `admits` keeps, parsed. Every reader that needs no byte offsets reads
        here.
        """
        out = []
        for line in lines:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if self.admits(rec):
                out.append(rec)
        return out

    #: How much of the transcript's TAIL is read for the agent's last words — the turn's text sits just before the call.
    LAST_WORDS_BYTES = 64 * 1024

    def _last_words(self, transcript_path) -> str:
        """"""
        if not transcript_path:
            return ""
        try:
            with Path(transcript_path).open("rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - self.LAST_WORDS_BYTES))
                tail = jsonl.lines(fh.read().decode("utf-8", errors="replace"))[1:]
        except OSError:
            return ""                                   # silent-ok: no transcript means no expected-red signal, not a failure
        blocks: list[tuple[str, str]] = []
        for rec in self.records(tail):
            sig = self.intent_signal(rec)
            if sig and sig[0] == INTENT_PROMPT:
                blocks.append((BLOCK_PROMPT, ""))
                continue
            msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
            for b in self._blocks(msg.get("content")):
                if b.get("type") == "tool_use":
                    blocks.append((BLOCK_CALL, ""))
                elif b.get("type") == "tool_result":
                    blocks.append((BLOCK_RESULT, ""))
                elif b.get("type") == "text" and msg.get("role") == "assistant" and (b.get("text") or "").strip():
                    blocks.append((BLOCK_TEXT, b["text"]))
        return words_about_call(blocks)

    #: How much of the transcript's tail `transcript_tail` reads — a turn's records, with room for a long turn.
    TAIL_BYTES = 4 * 1024 * 1024

    def transcript_tail(self, transcript_path) -> list[dict]:
        """The records at the end of the transcript (bounded), parsed — `[]` when unreadable. `turn_steps` cuts
        the turn.
        """
        if not transcript_path:
            return []
        try:
            with Path(transcript_path).open("rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - self.TAIL_BYTES))
                lines = jsonl.lines(fh.read().decode("utf-8", errors="replace"))[(1 if size > self.TAIL_BYTES else 0):]
        except OSError:
            return []                                   # silent-ok: no transcript means no turn to judge, not a failure
        return self.records(lines)

    def turn_steps(self, records) -> list[dict]:
        """ONE turn's tool calls, in order: `{name, input, output, failed, said, ts, id}` each, from Claude
        Code records. The ONE builder of a turn — the `Stop` hook and the replay both read a turn through
        it. Records before the last genuine prompt are not this turn and are dropped; `said` is
        `words_about_call` at each call.
        """
        recs = [r for r in records if self.admits(r)]   # whoever parsed them, the turn admits by type
        last_prompt = max((i for i, r in enumerate(recs)
                           if (sig := self.intent_signal(r)) and sig[0] == INTENT_PROMPT), default=-1)
        blocks: list[tuple[str, str]] = [(BLOCK_PROMPT, "")]
        steps: list[dict] = []
        by_id: dict = {}
        for r in recs[last_prompt + 1:]:
            msg = r.get("message") if isinstance(r.get("message"), dict) else {}
            for b in self._blocks(msg.get("content")):
                if b.get("type") == "text" and msg.get("role") == "assistant" and (b.get("text") or "").strip():
                    blocks.append((BLOCK_TEXT, b["text"]))
                elif b.get("type") == "tool_use":
                    blocks.append((BLOCK_CALL, ""))
                    step = {"name": b.get("name") or "", "input": b.get("input") or {}, "output": "", "failed": False,
                            "said": words_about_call(blocks), "ts": str(r.get("timestamp") or ""),
                            "id": str(b.get("id") or "")}
                    steps.append(step)
                    by_id[b.get("id")] = step
                elif b.get("type") == "tool_result":
                    blocks.append((BLOCK_RESULT, ""))
                    step = by_id.get(b.get("tool_use_id"))
                    if step is not None:
                        c = b.get("content")
                        step["output"] = ("\n".join(x.get("text", "") for x in c if isinstance(x, dict))
                                          if isinstance(c, list) else str(c or ""))
                        step["failed"] = bool(b.get("is_error"))
        return steps

    def emit_text(self, text: str, event: str) -> str:
        """Advisor text in the shape `event` delivers to the model — the one home of that rule, for a card and
        for what is said at an unexpected failure.
        """
        if not text:
            return ""
        if event in self.PLAIN_STDOUT_EVENTS:
            return text
        return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})

    def emit_alert(self, user_text: str, model_text: str, event: str) -> str:
        """`systemMessage` for the PERSON + `hookSpecificOutput.additionalContext` for the MODEL, as ONE JSON
        object.
        """
        return json.dumps({"systemMessage": user_text,
                           "hookSpecificOutput": {"hookEventName": event, "additionalContext": model_text}})

    def intent_signal(self, record: dict) -> tuple[str, str] | None:
        """Claude Code's records: an assistant record's TEXT blocks are the agent's intent; a user record
        carrying text that is not harness-written (`is_machine_turn`, `isMeta`), or a prompt absorbed
        mid-turn (`queued_command`, as `import_transcript` reads it), is a genuine prompt. A `tool_result`
        is neither — it sits between the agent's text and its next call.
        """
        if record.get("type") == "attachment":
            att = record.get("attachment")
            if isinstance(att, dict) and att.get("type") == "queued_command" and att.get("commandMode") == "prompt":
                return INTENT_PROMPT, ""
            return None
        msg = record.get("message")
        if not isinstance(msg, dict) or record.get("isMeta"):
            return None
        texts = [b.get("text") or "" for b in self._blocks(msg.get("content")) if b.get("type") == "text"]
        texts = [t for t in texts if t.strip()]
        if msg.get("role") == "assistant":
            return (INTENT_TEXT, "\n".join(texts)) if texts else None
        if msg.get("role") == "user" and any(not self.is_machine_turn(t) for t in texts):
            return INTENT_PROMPT, ""
        return None

    PLAIN_STDOUT_EVENTS = frozenset({
        "UserPromptSubmit", "UserPromptExpansion", "SessionStart", "PostModelSwitch"})

    def emit(self, card: Card | None, checkpoint: str | None = None) -> str:
        """The card, in whatever shape THIS event delivers to the model (`ADV-01`)."""
        return self.emit_said([], card, checkpoint)

    @staticmethod
    def _event_of(checkpoint: str | None) -> str:
        """`PreToolUse[Bash]` → `PreToolUse`: the vendor names the EVENT, our checkpoint vocabulary qualifies
        it by tool (`schema.CHECKPOINTS`). One home for that split, here.
        """
        return str(checkpoint or "").split("[", 1)[0]

    def emit_said(self, notes: list[str], card: Card | None, checkpoint: str | None, event: str = "") -> str:
        """Everything one hook run says, in the ONE shape this event delivers."""
        text = super().emit_said(notes, card, checkpoint)
        if not text or checkpoint is None:
            return text                       # silence, or render-only — see `TerminalAdapter.emit`
        # The event the terminal REPORTED decides the shape; the checkpoint's only where it reported none (a run
        # typed by hand). A checkpoint is our label for the moment, and a label can be wrong; the event cannot.
        return self.emit_text(text, event or self._event_of(checkpoint))

    def reaches_model(self, event: str, checkpoint: str | None) -> bool:
        """The contract is the authority on what CANNOT reach the model (`hooks_contract.DELIVERY`: `Stop`,
        `SubagentStop`, `SessionEnd`, `PreCompact`). The event the terminal reported decides; without one,
        the checkpoint's. An event the contract does not name gets the JSON envelope, as in `emit_text` —
        wrapped and visible, never plain and lost.
        """
        from engram import hooks_contract
        declared = hooks_contract.DELIVERY.get(event or self._event_of(checkpoint))
        return declared is None or declared.reaches_model

    #: Where Claude Code keeps its own session record. **Read-only, and read ONLY for the failure
    #: bit** — the hook trace remains the source of what happened: hooks are the SOURCE, a vendor
    #: transcript is an OPTIONAL enrichment. This is the enrichment, not the base.
    TRANSCRIPTS = Path.home() / ".claude" / "projects"
    #: Claude Code's own prompt log: every prompt, with its project and session, kept past the transcript cleanup.
    HISTORY = Path.home() / ".claude" / "history.jsonl"

    def command_outcomes(self, session_id: str) -> list[tuple[str, bool]] | None:
        """`(command, failed)` pairs from Claude Code's transcript, or `None` for an unknown id."""
        got = self.command_outcomes_since(session_id, 0, {})
        if got is None:
            return None                     # this session was not recorded by this terminal
        pairs, _end, waiting = got
        # A call with no result yet is counted as it always was here (not failed) — `commands.fold_outcomes` mirrors it.
        return (pairs + [(c, False) for c in waiting.values()]) or None

    def command_outcomes_since(self, session_id: str, start: int = 0, waiting: "dict | None" = None,
                               max_bytes: "int | None" = None):
        """`(pairs, end, waiting)` from byte `start` to the last COMPLETE record, or to the first record
        boundary `max_bytes` on — the ONE parser.
        """
        transcript = self.transcript_for(session_id)
        if transcript is None:
            return None                     # this session was not recorded by this terminal
        end = self.complete_end(transcript, start)
        carried = dict(waiting or {})
        order: list[str] = list(carried)
        result: dict[str, bool] = {}
        if max_bytes and end - start > max_bytes:
            with Path(transcript).open("rb") as fh:
                fh.seek(start + max_bytes - 1)
                fh.readline()                          # to the end of the record this byte is in
                end = fh.tell()
        for rec in self._stream(transcript, start, end, needle=b"tool_"):   # both block types are named `tool_…`
            msg = rec.get("message")
            blocks = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(blocks, list):
                continue
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") == "Bash":
                    cmd = (b.get("input") or {}).get("command")
                    if cmd and b.get("id"):
                        carried[b["id"]] = str(cmd)
                        order.append(b["id"])
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in carried:
                    result[b["tool_use_id"]] = bool(b.get("is_error"))
        pairs = [(carried[i], result[i]) for i in order if i in result]
        still = {i: carried[i] for i in order if i not in result}
        return pairs, end, still

    def import_transcript(self, transcript, start: int = 0, end: int | None = None) -> list[dict]:
        """Claude Code's `.jsonl` → the core's turn vocabulary. Moved here from `digest.py`."""
        return list(self.iter_events(transcript, start, end))

    def _stream(self, transcript, start: int = 0, end: int | None = None, needle: bytes = b""):
        """The admitted records of `[start, end)`, parsed ONE LINE AT A TIME: the slice is never held, decoded
        or split whole (that peaked at ~7.5× the file — 294 MB for a 39 MB transcript). A line reaching past
        `end` is a record the vendor is still writing, as `complete_end` frames it: it is not read. `needle`
        skips, unparsed, a line that cannot be what the caller looks for.
        """
        with Path(transcript).open("rb") as fh:
            if start:
                fh.seek(start)          # binary: a TextIOWrapper.seek takes only a tell() cookie
            pos = start
            for raw in fh:
                pos += len(raw)
                if end is not None and pos > end:
                    break
                if needle and needle not in raw:
                    continue
                line = raw.decode("utf-8", errors="replace")
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if self.admits(rec):
                    yield rec

    def iter_events(self, transcript, start: int = 0, end: int | None = None):
        """Claude Code's `.jsonl` → the core's turn vocabulary, STREAMED: the ONE parser `import_transcript`
        lists.
        """
        delivered: set = set()
        for obj in self._stream(transcript, start, end, needle=b"user"):
            msg = obj.get("message")
            if isinstance(msg, dict) and msg.get("role") == "user":
                delivered.update(b.get("text") for b in self._blocks(msg.get("content")) if b.get("type") == "text")
        for obj in self._stream(transcript, start, end):
            msg = obj.get("message")
            if not isinstance(msg, dict):
                att = obj.get("attachment") if obj.get("type") == "attachment" else None
                # Keyed on `commandMode`, not `humanTurn`: store-wide, 2,387 prompt attachments predate that flag
                # (48 carry it); `task-notification` (2,237) is harness text and never a turn.
                if (isinstance(att, dict) and att.get("type") == "queued_command" and att.get("commandMode") == "prompt"
                        and att.get("prompt") and att["prompt"] not in delivered):
                    delivered.add(att["prompt"])
                    yield {"at": att.get("timestamp") or obj.get("timestamp", ""), "event": "user",
                                "payload": {"text": att["prompt"]}}
                continue
            role = msg.get("role")
            if role not in ("user", "assistant"):
                continue                       # a role we do not know is not a turn — never a default
            for i, b in enumerate(self._blocks(msg.get("content"))):
                # every turn's SOURCE — its record and block — so capture appends it at most once. A tool turn
                # is captured too (rendered as the assistant's evidence line), so it carries one as well.
                tag = {"src": f"{obj['uuid']}#{i}"} if obj.get("uuid") else {}
                if b.get("type") == "text" and b.get("text"):
                    yield {"at": obj.get("timestamp", ""), "event": role,
                                "payload": {"text": b["text"]}, **tag}
                elif b.get("type") == "tool_use":
                    yield {"at": obj.get("timestamp", ""), "event": "tool",
                                "payload": {"tool": b.get("name", ""), "phase": "pre",
                                            "input": b.get("input") or {}}, **tag}
                elif b.get("type") == "tool_result":
                    rc = b.get("content")
                    yield {"at": obj.get("timestamp", ""), "event": "tool",
                                "payload": {"tool": "result", "phase": "post",
                                            "output": rc if isinstance(rc, str) else rc,
                                            "is_error": b.get("is_error")}, **tag}


    @staticmethod
    def _blocks(content) -> list[dict]:
        """A message's content as a list of blocks: a string is one text block; anything else is no block."""
        if isinstance(content, str):
            return [{"type": "text", "text": content}]
        return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []

    def prompt_history(self):
        """`~/.claude/history.jsonl`, the ONE place this vendor's prompt log is known: `{session, project, at,
        text}` per prompt, in file order. A torn or partial line is skipped (the log is appended live).
        """
        import json
        from datetime import datetime, timezone
        try:
            fh = open(self.HISTORY, "rb")
        except OSError:
            return
        with fh:
            for raw in fh:
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue                  # silent-ok: a line still being written is read next time
                sid, ts, text = r.get("sessionId"), r.get("timestamp"), (r.get("display") or "").strip()
                if not sid or not isinstance(ts, (int, float)) or not text:
                    continue
                yield {"session": sid, "project": Path(r.get("project") or "").name,
                       "at": datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "text": text}

    def transcript_for(self, alias: str):
        """`~/.claude/projects/*/<alias>.jsonl` — the ONE place this vendor's file layout is known."""
        if not alias:
            return None
        hits = sorted(self.TRANSCRIPTS.glob(f"*/{alias}.jsonl"))
        return hits[0] if hits else None

    def transcript_place(self) -> str:
        """The same layout `transcript_for` reads, said for a reader: any one folder under `TRANSCRIPTS`."""
        return str(self.TRANSCRIPTS / "<any project folder>" / "<terminal id>.jsonl")

    def complete_end(self, transcript, start: int = 0) -> int:
        """Just past the last newline at or after `start` — JSONL frames one record per line."""
        from pathlib import Path as _Path
        step = 64 * 1024
        with _Path(transcript).open("rb") as _fh:
            _fh.seek(0, 2)
            hi = _fh.tell()
            while hi > start:
                lo = max(start, hi - step)
                _fh.seek(lo)
                chunk = _fh.read(hi - lo)
                k = chunk.rfind(b"\n")
                if k >= 0:
                    return lo + k + 1
                hi = lo
        return start
    def host_session_id(self, payload: dict) -> str:
        """Claude Code's `session_id`, on every hook payload. Only ever an alias."""
        return str((payload or {}).get("session_id") or "")

    def owner_binding(self) -> tuple[int, int] | None:
        """The `claude` process that owns this session."""
        import os
        from engram import procs
        declared = os.environ.get("CLAUDE_PID", "")
        pid = int(declared) if declared.isdigit() else os.getppid()
        if pid <= 1:
            pid = os.getpid()
        started = procs.started_at(pid)
        return None if started is None else (pid, started)

    def owner_candidates(self) -> list[tuple[int, int]]:
        """Our own ancestry, nearest first — `procs.ancestry()`."""
        from engram import procs
        return procs.ancestry()

    def owner_alive(self, binding) -> bool | None:
        """Is the recorded owner still THAT process, and not a zombie? `procs.still_running`, the one answer
        for a record we wrote: a killed `claude` stays in the table as a zombie with its pid and start time,
        and `owner_alive` alone called it alive — so its session was never continued.
        """
        from engram import procs
        return procs.still_running(binding.owner_pid, binding.owner_started)

    def supplies_command_outcomes(self) -> bool:
        """The transcript directory has to EXIST — that is the whole precondition, so it is what is checked.
        Answering a constant `True` would claim the capability on a box where Claude Code was never
        installed, which is the honest-degradation case this method exists for.
        """
        return self.TRANSCRIPTS.is_dir()


#: The registry `--terminal` resolves against. Codex lands here beside Claude Code when it is wired.
ADAPTERS: dict[str, type[TerminalAdapter]] = {
    ClaudeCodeAdapter.name: ClaudeCodeAdapter,
}

DEFAULT_TERMINAL = ClaudeCodeAdapter.name


def get(name: str | None = None) -> TerminalAdapter:
    """The adapter for `name` (default: Claude Code). Unknown name ⇒ the default, because an advisor must
    never break a session over a flag typo — it is advisory, and silence/imperfection beats a traceback
    in someone's terminal.
    """
    return ADAPTERS.get(name or DEFAULT_TERMINAL, ClaudeCodeAdapter)()


_TOOL_OUT_CHARS = 800


def timed_messages_from_transcript(transcript: Path, terminal: str | None = None,
                                   start: int = 0, end: int | None = None, src: bool = False) -> list[tuple]:
    """`(at, role, text)` per turn — the turns capture appends, each with its SOURCE time, a PROJECTION of
    the adapter's import (never a second parser). The ONE rendering of a tool turn: capture appends from
    it and the repair that removes doubled turns from a stored page compares the page against it, so
    what the repair expects can never drift from what capture wrote. Its time decides whose turn it is:
    the conversation open when it was said. (It replaced `messages_from_transcript`, which dropped the
    time — new path, old deleted.)
    """
    out: list[tuple[str, str, str]] = []
    # STREAMED — each tool output is truncated as it is rendered, so no list of untruncated outputs is ever held.
    for e in get(terminal).iter_events(transcript, start, end):
        kind = e.get("event")
        p = e.get("payload") or {}
        at = str(e.get("at") or "")
        if kind in ("user", "assistant"):
            if p.get("text"):
                out.append((at, kind, p["text"], e.get("src", "")) if src else (at, kind, p["text"]))
        elif kind == "tool":
            # A tool turn is rendered as ONE line of evidence and attributed to the assistant, which
            # is whose action it was. `is_substantive` and the distiller both count on that.
            bits = []
            if p.get("tool"):
                bits.append(f"[ran {p['tool']}] {str(p.get('input') or '')[:400]}")
            if p.get("output") not in (None, "", {}):
                bits.append(f"[output] {str(p['output'])[:_TOOL_OUT_CHARS]}")
            if bits:
                text = "\n".join(bits)
                out.append((at, "assistant", text, e.get("src", "")) if src else (at, "assistant", text))
    return out


# ⚠️ Its partner, moved with it. `timed_messages_from_transcript` calls this, so leaving it behind
# in the module it came from would have made the adapter a half-move: a "new path" that keeps one
# foot in the old one.

def events_from_transcript(transcript: Path, terminal: str | None = None,
                           start: int = 0, end: int | None = None) -> list[dict]:
    """A historical transcript in OUR turn vocabulary — delegated to the terminal ADAPTER."""
    from engram.advise import adapters
    return adapters.get(terminal).import_transcript(transcript, start, end)


FIDELITY = ("live", "full", "prose-only")


