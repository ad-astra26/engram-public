"""What the terminal MUST call, for Engram to have a transcript at all — the one declaration."""
from __future__ import annotations

from dataclasses import dataclass

REQUIRED: dict[str, tuple[tuple[str, str], ...]] = {
    "SessionStart": (
        ("session-open",
         "mints the canonical 32-hex session id. Without it a session has no identity, so its page, "
         "its frames and its threads cannot be joined to each other or to an arc."),
    ),
    "UserPromptSubmit": (
        ("capture",
         "records the user's prompt as a `user` turn. Without it the transcript has no asks — and the "
         "page TITLE degrades to the literal string `session`, because the title is derived from the "
         "session's own prose."),
    ),
    "PostToolUse": (
        ("capture",
         "records the tool call AND its result — input and output stored whole. Without it the page "
         "has headings and no evidence: measured 1124 events rendering as 1124 empty blockquotes."),
    ),
    "Stop": (
        ("capture",
         "records the assistant's turns. Claude Code's hooks do not deliver assistant text, so this "
         "is the moment the adapter reads the vendor file to fill our trace — the ONE place vendor "
         "format is translated in."),
    ),
    "SubagentStop": (
        ("capture",
         "the same, for a subagent's turns. Without it a session that delegated work records the "
         "delegation and none of the reasoning."),
    ),
    "SessionEnd": (
        ("session-ending",
         "records the end as a request the daemon's fast lane drains into the close, the discussion page and the "
         "framing. Without it a session is closed only by the owner-death backstop, without its exact "
         "reason or transcript, and up to a lane later."),
    ),
}

TIMEOUT_S: dict[str, int] = {
    "session-start": 60,
    "capture": 60,
    "observe": 60,
    "session-catchup": 60,
    "turn-end": 60,
    "session-open": 30,
    "work-auto": 30,
    "advise --stdin": 30,
    "guard --stdin": 30,
    "arc-gate": 30,
    "pre-compact": 30,
    "session-ending": 5,
}
#: A hook that bounds ITSELF, and where its budget lives. A recorder that gives up at its own budget hands its work to
#: the daemon; one the terminal cuts hands nothing over. So the budget must end before the limit.
OWN_BUDGETS: dict[str, tuple[str, str]] = {
    "capture": ("engram.cli", "CAPTURE_BUDGET_S"),
    "arc-gate": ("engram.arc", "ARC_GATE_BUDGET_S"),
}
#: What a hook needs between its own budget and the terminal's limit: to start, read its payload, hand over.
LIMIT_MARGIN_S = 10


def unlimited(installed: "list[tuple[str, str, object]]") -> "list[tuple[str, str, int]]":
    """`(event, subcommand, declared limit)` for every installed hook that does not carry its limit — none
    at all, or a longer one. A command this contract declares no limit for (a legacy one) is not judged.
    """
    return [(ev, sub, TIMEOUT_S[sub]) for ev, sub, limit in installed
            if sub in TIMEOUT_S and (not isinstance(limit, (int, float)) or limit > TIMEOUT_S[sub])]


#: the event this contract's terminal fires before compacting, as ITS adapter declares it.
from engram.advise.adapters import ClaudeCodeAdapter as _ContractTerminal   # noqa: E402 — the contract's terminal
_COMPACTION_EVENT = _ContractTerminal().compaction_event()

#: Hook event → ((subcommand, what is LOST), …). Absent ⇒ a feature is missing and says so.
ADVISED: dict[str, tuple[tuple[str, str], ...]] = {
    "SessionStart": (
        ("session-start", "the recall banner — Engram runs but surfaces nothing at session open."),
        ("session-catchup", "crash recovery for a session whose `session-end` never completed."),
        ("work-auto", "automatic work-claims from git status."),
    ),
    "UserPromptSubmit": (("advise --stdin", "mid-session recall on the prompt."),),
    "PreToolUse": (
        ("advise --stdin", "recall before a command runs — the `command` engram surface."),
        ("guard --stdin",
         "the gate that can refuse a known destructive shell command before it runs, and the start stamp of each "
         "shell call, which says which commits that call made. Without it nothing is refused, and a commit is "
         "attributed without the call's own window."),
    ),
    "Stop": (
        ("turn-end",
         "a costly or repeated failure this turn is offered a prefilled save. Without it the failures "
         "engram did not hold stay unwritten."),
        ("arc-gate",
         "keeps THIS session's arc current at each completed reply. Without it the arc is written "
         "only if the model remembers to run `arc-so-far` — measured over 14 days on the project "
         "that built the feature: ZERO arcs, so `▶ NEXT` at session start had nothing to lead with."),
    ),
    "PostToolUse": (
        ("observe", "command outcomes for the command miner."),
        ("work-auto", "work-claims after an edit."),
        ("advise --stdin", "what engram holds for a failure read from a command's OUTPUT, before the "
                           "agent reasons about it."),
    ),
    "PostToolUseFailure": (
        ("advise --stdin", "what engram holds for a command the terminal says FAILED."),
    ),
    _COMPACTION_EVENT: (
        ("pre-compact",
         "records a framing CHECKPOINT and refreshes the derived frame while the context that explains it "
         "still exists. Without it a long session is framed only from trace growth, and "
         "the `SessionStart:compact` that follows shows whatever the last daemon pass left, which "
         "is the state BEFORE the work being compacted."),
    ),
}


def missing(wired: dict[str, set[str]]) -> list[tuple[str, str, str]]:
    """`(event, subcommand, why)` for every REQUIRED entry absent from `wired`."""
    return [(ev, cmd, why) for ev, reqs in REQUIRED.items()
            for cmd, why in reqs if cmd not in wired.get(ev, set())]


def missing_advised(wired: dict[str, set[str]]) -> list[tuple[str, str, str]]:
    """The same, for `ADVISED` — reported, never fatal."""
    return [(ev, cmd, why) for ev, reqs in ADVISED.items()
            for cmd, why in reqs if cmd not in wired.get(ev, set())]


@dataclass(frozen=True)
class Delivery:
    """How a hook event's output reaches the model, if it does at all."""

    #: Plain stdout is injected into context.
    plain_stdout: bool
    #: A JSON `hookSpecificOutput.additionalContext` form exists.
    additional_context: bool
    why: str
    user_message: bool = True

    @property
    def reaches_model(self) -> bool:
        """Whether ANY form on this event can put text in front of the model."""
        return self.plain_stdout or self.additional_context


DELIVERY: dict[str, Delivery] = {
    "SessionStart": Delivery(True, True,
        "one of the four events whose plain stdout is injected; ALSO a JSON `hookSpecificOutput.additionalContext` "
        "and a user-facing `systemMessage` (read from the Claude Code 2.1.296 binary). `source` is one of "
        "startup/resume/clear/compact/fork; the post-compaction fire is the ONLY moment a dropped context can be "
        "handed the frame back. An `unassigned` session's alert rides `systemMessage` + `additionalContext`."),
    "UserPromptSubmit": Delivery(True, True,
        "plain stdout is injected; it also supports `additionalContext`. The advisor's mid-session "
        "recall rides here."),
    "PreToolUse": Delivery(False, True,
        "a DECISION event: plain stdout is NOT injected, and context must go in "
        "`hookSpecificOutput.additionalContext`. `ADV-01` — the advisor printed plain text here and "
        "every card was discarded."),
    "PostToolUse": Delivery(False, True,
        "the same decision shape as `PreToolUse`: context goes in `hookSpecificOutput.additionalContext`. "
        "Engram speaks here when a command's output shows an unexpected failure; the other hooks only record."),
    "PostToolUseFailure": Delivery(False, True,
        "a failed tool call (Claude Code 2.1.295: `error`, `is_interrupt`, `duration_ms`); `hookSpecificOutput."
        "additionalContext` reaches the model — read from the installed binary. Engram speaks here."),
    "Stop": Delivery(False, False,
        "neither: the model sees a `{\"decision\": \"block\", \"reason\": …}` JSON on stdout with "
        "exit 0, which is a control response, not injected context. ⚠️ exit 2 + stderr renders in "
        "the USER's terminal as `Stop hook error`, so engram never uses it. "  # the arc printed there after every stop
        "`arc-gate` is declared model-facing because the block's `reason` IS how it speaks."),
    "SubagentStop": Delivery(False, False, "as `Stop`. Engram only records here."),
    "SessionEnd": Delivery(False, False,
        "the session is over; there is no context left to inject into. Engram only seals here."),
    "PreCompact": Delivery(False, False,
        "🚨 stdout goes to the debug log and, unlike the decision events, there is NO "
        "`additionalContext` form at all — it is not a decision event. It supports `systemMessage`, "
        "which is a line for the PERSON. **Nothing said here can reach the model**. Its "
        "job is therefore to WRITE while the context still exists, so the `SessionStart:compact` "
        "that follows has something true to show."),
}

#: 🔑 Commands whose WHOLE PURPOSE is to put text in front of the model. Everything else records,
#: seals or writes, and is indifferent to where its stdout lands. Declared with the reason, because
#: *"is this command's output for the model?"* is a judgement no parser can make.
MODEL_FACING: dict[str, str] = {
    "session-start": "the recall banner and, after a compaction, the frame itself",
    "advise --stdin": "a card is only worth sealing an offer for if I can read it (ADV-01)",
    "arc-gate": "the block's `reason` is the ask; a Stop decision is how that event speaks",
}


def undeliverable(wired: dict[str, set[str]] | None = None,
                  model_facing: dict[str, str] | None = None) -> list[tuple[str, str, str]]:
    """`(event, command, why)` for every model-facing command wired where nothing can reach the model."""
    facing = MODEL_FACING if model_facing is None else model_facing
    if wired is None:
        wired = {}
        for table in (REQUIRED, ADVISED):
            for ev, reqs in table.items():
                wired.setdefault(ev, set()).update(cmd for cmd, _ in reqs)
    out: list[tuple[str, str, str]] = []
    for ev, cmds in sorted(wired.items()):
        form = DELIVERY.get(ev)
        if form is None:
            out.append((ev, ", ".join(sorted(cmds)),
                        "the event's delivery form is UNDECLARED — fail closed, because an "
                        "undeclared form is an assumption about the terminal"))
            continue
        if form.reaches_model or ev in _SPEAKS_BY_DECISION:
            continue
        for cmd in sorted(cmds):
            if cmd in facing:
                out.append((ev, cmd, f"{facing[cmd]} — but {ev}: {form.why}"))
    return out


#: Events where the model IS reached, just not by an injected-stdout form. Declared, never inferred:
#: `Stop`'s `{"decision": "block", "reason": …}` is a control response the model reads.
_SPEAKS_BY_DECISION = frozenset({"Stop"})
