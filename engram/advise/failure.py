"""An UNEXPECTED ENVIRONMENT FAILURE, read from a tool's output."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ERR_LINE = re.compile(r"(Traceback|Error\b|error:|FAILED|fatal:|denied|No such file|not found|refused|"
                      r"timed? ?out|Exit code [1-9]|AssertionError|assert )", re.I)
#: A failure visible in the OUTPUT. `N failed` counts only in a pytest SUMMARY (`=== 2 failed, … ===` or `2 failed,
#: 40 passed in …`): a harvest of recorded sessions found `INFO last heartbeat … 1760 prior iterations, 14 failed`, a
#: healthy log line.
TEXT_FAIL = re.compile(r"Traceback \(most recent call last\)|^E\s+\w+(Error|Exception)\b|^FAILED |"
                       r"^(=+ )?[1-9]\d* failed(,| in )|"
                       r"(^|: )\w*(Error|Exception): |(^|: )error(\[\w+\])?: |^fatal: |command not found|"
                       r"No such file or directory|Permission denied|Connection refused", re.M)
#: Commands whose output is FILE CONTENT, not a status: their text may name an error without anything having failed.
READERS = {"grep", "rg", "cat", "sed", "head", "tail", "less", "awk", "cut", "ls", "find", "wc", "diff", "echo",
           "printf", "jq", "sort", "uniq", "tr", "stat", "file", "nl", "column"}
GIT_CONTENT = frozenset({"log", "show", "diff", "grep", "blame", "cat-file", "ls-files", "ls-tree", "status", "shortlog",
                         "reflog", "whatchanged", "format-patch", "range-diff", "annotate"})
#: git's global options that take a VALUE as the next word — skipped to reach the subcommand (`git -C repo show …`).
_GIT_VALUE_OPTS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"})
PREDICATES = frozenset({"test", "[", "[[", "cmp"})
GIT_PREDICATES = frozenset({"merge-base"})
EXPECTED_RED = re.compile(r"\b(red\b|falsif|should fail|must fail|expect(ed)? (it )?to fail|fails? first|"
                          r"before the (fix|code|change)|failing test|goes? red|must die|sabotage|proofs? first|"
                          r"expect red)", re.I)
NOISE = re.compile(r"^<tool_use_error>|exceeds maximum allowed tokens|File has not been read yet|"
                   r"File has been modified since read|^Not run: the response that made this tool call was stopped|"
                   r"^PreToolUse:\w+ hook error: ")
GENERIC = frozenset({"traceback (most recent call last", "ls: cannot access", "e assertionerror", "not to contain",
                     "command not found", "no such file or directory", "permission denied", "connection refused",
                     "assertionerror", "assertionerror: expected", "filenotfounderror: [errno", "failed tests",
                     "modulenotfounderror: no module named"})
TEST_RUNNER = re.compile(r"\b(pytest|vitest|jest|mocha|forge test|cargo test|go test|npm (run )?test|"
                         r"pnpm (run )?test|yarn test|npx playwright test)\b")
#: An assertion's shape, in the runners above: `assert …`, `AssertionError`, `expected … to …`.
_ASSERTION = re.compile(r"\bassert(ion)?(error)?\b|\bexpected\b.*\bto (be|equal|deeply equal|contain|have|match)\b",
                        re.I)
_BARE_EXIT = re.compile(r"^exit code \d+$", re.I)
_LOG_LINE = re.compile(r"^(\w{3} [ \d]\d \d\d:\d\d:\d\d \S+ [^\s:]+(\[\d+\])?: |"
                       r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d([,.]\d+)?\s+(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\b)")
#: …a TEST REPORT names the agent's own code failing its test (samples 2, 5, 11: `FAILED tests/…`);
_TEST_REPORT = re.compile(r"^(FAILED |ERROR |E\s{2,}\S)")
#: …an INLINE script's own exception is the agent's code (sample 12: `ZeroDivisionError` in `python - <<EOF`);
_INLINE = re.compile(r"\b(python[\d.]*|node|ruby|perl)\s+(-c|-e)\b|\b(python[\d.]*|node)\s+-\s*(<<|$)", re.M)
#: …unless the exception is the ENVIRONMENT's — a missing module, a permission, the network — whoever ran into it.
ENV_EXCEPTIONS = frozenset({"ModuleNotFoundError", "ImportError", "PermissionError", "ConnectionError",
                            "ConnectionRefusedError", "ConnectionResetError", "ConnectionAbortedError", "TimeoutError",
                            "BrokenPipeError", "gaierror", "SSLError"})
_EXC = re.compile(r"\b(\w+(?:Error|Exception))\b")
CODE_EXCEPTIONS = frozenset({"AssertionError", "SyntaxError"})
#: …and a missing file in the session's OWN scratchpad is the agent's (sample 11). ⚠️ Claude Code's layout
#: (`/tmp/claude-<uid>/<project>/<session uuid>/scratchpad/`) — the one terminal fact in this module; it moves to the
#: adapter when a second terminal ships.
OWN_SCRATCH = re.compile(r"/tmp/claude-\d+/[^\s/'\"]+/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/scratchpad/")
#: A pytest SUMMARY line says THAT tests failed and nothing about which error — the line to fall back on, never to lead.
_SUMMARY = re.compile(r"^(=+ )?\d+ (failed|passed|error)")
_PLACEHOLDER = re.compile(r"<[nphq]>")


@dataclass(frozen=True)
class Failure:
    error: str                          # the most informative line of the output
    signature: str                      # `error_signature(error)`: the dedup key
    literals: tuple[str, ...] = field(default_factory=tuple)   # its SPECIFIC literal runs, generic ones removed
    via: str = "text"                   # "exit" (the terminal said so) or "text" (read from the output)


def error_line(text: str) -> str:
    """The most informative line of a failed result: the LAST line naming an error, else the last non-empty
    line.
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    failing = [ln for ln in lines if TEXT_FAIL.search(ln)]
    # A summary (`=== 1 failed in 0.1s ===`) comes LAST and says nothing: the error line above it is the one to match.
    hits = [ln for ln in failing if not _SUMMARY.match(ln)] or failing or [ln for ln in lines if ERR_LINE.search(ln)]
    return (hits[-1] if hits else (lines[-1] if lines else ""))[:300]


def error_signature(line: str) -> str:
    """The error with what varies between occurrences removed: quoted text, paths, hex, numbers."""
    s = line.lower()
    s = re.sub(r"(['\"`]).*?\1", "<q>", s)
    s = re.sub(r"(~|\.{0,2})?/[\w.\-/]+", "<p>", s)
    s = re.sub(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{7,}\b", "<h>", s)
    s = re.sub(r"\b\d+(\.\d+)?\b", "<n>", s)        # whole numbers only: `sqlite3` is a name, not a count
    return " ".join(s.split())[:160]


def literals(signature: str) -> list[str]:
    """The LITERAL runs of an error signature (what never varies between occurrences), long enough to mean
    something.
    """
    return [s for s in (s.strip(" :.,()[]'\"") for s in _PLACEHOLDER.split(signature)) if len(s) >= 12]


def git_subcommand(command: str) -> str:
    """The subcommand of the first `git` in `command`, past git's global options — `""` when there is none."""
    import shlex
    try:
        toks = shlex.split(command)
    except ValueError:
        toks = command.split()
    for i, tok in enumerate(toks):
        if tok == "git" or tok.endswith("/git"):
            j = i + 1
            while j < len(toks) and toks[j].startswith("-"):
                j += 2 if toks[j] in _GIT_VALUE_OPTS else 1
            return toks[j] if j < len(toks) else ""
    return ""


def is_reader(command: str) -> bool:
    """Is this command's output FILE CONTENT (so an error word in it is not a failure)? The ONE definition
    — the episode instrument asks it too. git is a reader only for its content subcommands.
    """
    head = operation_head(command)
    if head == "git":
        return git_subcommand(command) in GIT_CONTENT
    return head in READERS


def prints_content(command: str) -> bool:
    """Does ANY shell part of `command` print FILE CONTENT (`is_reader`)? The ONE answer for the text path,
    the exit path and the episode instrument. 🚨 The text path asked `is_reader` of the FIRST part, so
    `nproc; …; tail -8 hooks.log` printing a logged `BrokenPipeError` read as this turn's failure. A
    heredoc body is data, never a part (`bodies=False`). ⛔ A reader at the END of a pipe prints what
    flowed INTO it, not a file — `git rev-parse … 2>&1 | cat`, `widgetctl status 2>&1 | tail -5` — so
    its upstream decides.
    """
    from engram import commands
    return any(sep != "|" and is_reader(part) for sep, part in commands.simple_commands(command, bodies=False))


def _needs_a_failure_line(command: str) -> bool:
    """Does ANY simple command of `command` print file content or answer by its exit? Then its output may
    name an error without anything failing, and its exit may be planned — so only a failure-SHAPED line
    (`TEXT_FAIL`) may be the error. The exit path skipped this, and `error_line`'s broad `ERR_LINE`
    fallback named an nginx `proxy_read_timeout 1h;`, a `git log` subject and a Solidity `error
    ZeroWork();` as errors.
    """
    from engram import commands
    if prints_content(command):
        return True
    for _sep, part in commands.simple_commands(command, bodies=False):
        head = operation_head(part)
        if head in PREDICATES or (head == "git" and git_subcommand(part) in GIT_PREDICATES):
            return True
    return False


def operation_head(command: str) -> str:
    """The command's first operation word, as the command miner names it (`commands.signature_key`)."""
    from engram import commands
    return commands.signature_key(command).split("/")[0]


def read(tool: str, tool_input: dict, output: str, failed: bool, *, said: str = "",
         written: tuple[str, ...] = ()) -> Failure | None:
    """The unexpected environment failure in one tool result, or `None`."""
    command = str((tool_input or {}).get("command") or "")
    if tool != "Bash":
        return None                                     # command results only: never an MCP tool's, engram's included
    if command.lstrip().startswith("engram "):
        return None                                     # engram's own command: its failure is engram's defect, not a lesson
    text = output or ""
    if NOISE.search(text[:300]):
        return None
    text = "\n".join(ln for ln in text.splitlines() if not _LOG_LINE.match(ln.strip()))   # a log record is content
    if EXPECTED_RED.search(f"{(tool_input or {}).get('description') or ''} {said[-1500:]}"):
        return None
    if TEST_RUNNER.search(command) and any(w and w in command for w in written):
        return None                                     # the code under edit failing its own new test
    if failed:
        if _needs_a_failure_line(command) and not TEXT_FAIL.search(text):
            return None                                 # content and a planned exit, no failure-shaped line
        via = "exit"
    elif not prints_content(command) and TEXT_FAIL.search(text):     # every part, never the first alone
        via = "text"
    else:
        return None
    line = error_line(text)
    if not line or _BARE_EXIT.match(line):
        return None
    if TEST_RUNNER.search(command) and _ASSERTION.search(line):
        return None                                     # a test's assertion: the work, not the environment
    exc0 = _EXC.search(line)
    if (exc0 and exc0.group(1) in CODE_EXCEPTIONS) or OWN_SCRATCH.search(line):
        return None                                     # a code error, or the session's own file: the work itself
    if _TEST_REPORT.match(line) or _SUMMARY.match(line) or _INLINE.search(command):
        exc = _EXC.search(line)
        if not exc or exc.group(1) not in ENV_EXCEPTIONS:
            return None                                 # the agent's own code failing: a test report, an inline script
    sig = error_signature(line)
    specific = tuple(lit for lit in literals(sig) if lit not in GENERIC)
    if not specific:
        return None
    return Failure(error=line, signature=sig, literals=specific, via=via)


def quoted_by(text: str, literals: tuple[str, ...]) -> bool:
    """Does `text` (lower-cased) QUOTE the failure — one of its literals, or a literal's specific HEAD?"""
    for lit in literals:
        if lit in text:
            return True
        head = lit.rsplit(": ", 1)[0].strip(" :.,()[]'\"") if ": " in lit else ""
        if len(head) >= 12 and head not in GENERIC and head in text:
            return True
    return False


def kinds() -> tuple[str, ...]:
    """The kinds a failure may be answered by — the schema's `surfaces_at` at `POST_FAIL`, through
    `core.eligible_kinds` (one home: a kind is offered at a failure by declaring the moment, never by a
    list here).
    """
    from engram import schema
    from engram.advise import core
    return tuple(sorted(core.eligible_kinds(schema.POST_FAIL)))


def matches(root, found: Failure, command: str, project: str | None, k: int = 3) -> list[str]:
    """The pages engram holds for this failure, IN SCOPE: the one definition of what it means that engram
    has matches, the condition for speaking at a failure.
    """
    from pathlib import Path
    from engram import keys, router
    from engram.advise.core import _scope_applies
    from engram.store import Store, parse_page
    cited = router.ask(Path(root), f"{found.error} {command[:300]}", k, kinds=kinds()).citations
    if not cited:
        return []
    store = Store(Path(root))
    scopes, hosts = store.scopes(), frozenset(keys.addressed_hosts(command))
    kept = []
    for name in cited:
        path = store.page_path(name)
        if path is None:
            continue
        if not ((project and project in (parse_page(path).projects or [])) or _scope_applies(scopes.get(name), hosts)):
            continue
        if quoted_by(path.read_text(encoding="utf-8", errors="replace").lower(), found.literals):
            kept.append(name)
    return kept


# ── a failure's signature, recorded once per session; its repeat count a fold ───────────────────────

#: The sidechain of failures READ at the hook (`store/chains/failures.jsonl`): one `failure-seen` per (signature, session).
FAILURES_CHAIN = "failures"
#: The fold's version — a new one refuses every checkpoint the old step wrote (`Chain.fold`).
_SEEN_FOLD = "1"


def _seen(store) -> dict:
    """`{signature: [session, …]}` — every session that hit each signature, folded from the chain."""
    from engram.chain import Chain
    chain = Chain(store.chain_path(FAILURES_CHAIN))

    def step(state: dict, e) -> dict:
        if e.kind == "failure-seen":
            sessions = state.setdefault(e.page, [])
            if e.content_hash not in sessions:
                sessions.append(e.content_hash)
        return state
    return chain.fold(chain.fold_checkpoint("failure-seen"), _SEEN_FOLD, dict, step)


def record_seen(store, found: Failure, session_id: str | None) -> None:
    """Record that this session hit `found` — once per (signature, session). Every failure READ is
    recorded, matched or not: the ones no page holds are exactly the ones the turn's end asks about,
    whether the failure is worth a page. A rare duplicate from racing hooks is harmless — the count is
    of DISTINCT sessions.
    """
    if not session_id or session_id in _seen(store).get(found.signature, []):
        return
    from engram.chain import Chain
    Chain(store.chain_path(FAILURES_CHAIN)).append("failure-seen", found.signature, session_id)


def repeats(store, signature: str, session_id: str | None = None) -> int:
    """How many OTHER sessions hit this signature: the repeat signal for whether a failure is worth a page.
    A session is never its own repeat.
    """
    return len([s for s in _seen(store).get(signature, []) if s != session_id])


# ── at the turn's end, is this turn's failure worth a page? ──────────────────────────────────────────

#: The bars: calls or minutes spent after the failure, or earlier sessions.
COST_CALLS = 3
COST_MINUTES = 5.0
REPEAT_SESSIONS = 2


def _minutes(a: str, b: str) -> float:
    from datetime import datetime
    try:
        return (datetime.fromisoformat(b.replace("Z", "+00:00")) - datetime.fromisoformat(a.replace("Z", "+00:00"))
                ).total_seconds() / 60
    except ValueError:
        return 0.0                                      # silent-ok: an unparseable stamp costs the minutes bar, never the call


def _asked_about(step: dict, found: Failure, pages: list[str]) -> bool:
    """Did this step PULL what was offered at the failure — an `engram_ask` naming the error or one of the
    offered pages?
    """
    if step["name"] == "mcp__engram__engram_ask" or str(step["input"].get("command", "")).lstrip().startswith("engram ask"):
        import json as _json
        blob = (_json.dumps(step["input"]) + " " + step["output"]).lower()
        return found.error.lower()[:60] in blob or any(p in blob for p in pages)
    return False


#: `ssh`'s options that take a value — skipped to reach the host and the remote command.
_SSH_VALUE_OPTS = frozenset({"-o", "-i", "-p", "-l", "-F", "-J", "-b", "-c", "-D", "-E", "-L", "-R", "-S", "-W", "-w", "-m", "-e", "-Q", "-O"})


def _operation(command: str) -> str:
    """What a command DOES, for "the same operation succeeded": `commands.signature_key`, except that for
    `ssh <host> '<cmd>'` it is the REMOTE command's — the host is where, not what; found while building
    the prefilled save.
    """
    from engram import commands
    # from the BINARY on (`commands.operation_words`), so `timeout 120 ssh h '…'` and `cd /x && ssh h '…'` are
    # ssh commands too — read off the raw first word they were not, and any remote command of the same shape was the fix.
    toks = commands.operation_words(command)
    if toks and toks[0].split("/")[-1] == "ssh":
        j = 1
        while j < len(toks) and toks[j].startswith("-"):
            j += 2 if toks[j] in _SSH_VALUE_OPTS else 1
        remote = " ".join(toks[j + 1:])
        if remote:
            return "ssh>" + commands.signature_key(remote)
    if operation_head(command) == "git":
        return "git>" + git_subcommand(command)
    return commands.signature_key(command)


def _does(command: str, op: str) -> bool:
    """Does ANY simple command of `command` perform `op`? A fix is often chained — `ps …; git worktree
    unlock … && git worktree remove …` — and read off its first command it was a `ps`, so the failure's
    cost ran to the turn's end (49 calls for a fix in one). Split by the ONE splitter.
    """
    from engram import commands
    if not op:
        return _operation(command) == ""
    return any(_operation(part) == op for _sep, part in commands.simple_commands(command, bodies=False))


def _operations(command: str) -> "set[str]":
    """Every NAMED operation `command` ran. 🚨 The fix was paired by the FIRST part's operation, so `cd … &&
    cat >> d <<'EOF' … EOF …; systemctl --user is-active …` (first part `cd`, operation `""`) took an
    unrelated `cp … && python3` edit 14 calls later as what "worked"; the real fix was the next call.
    Navigation and announcements (`cd`, `export`, `echo`, …) run nothing worth pairing; a heredoc body
    is data.
    """
    from engram import commands
    named = set()
    for _sep, part in commands.simple_commands(command, bodies=False):
        word = (part.split() or [""])[0].split("/")[-1]
        if word in commands._NAVIGATION or word in commands._ANNOUNCEMENT:
            continue
        if (op := _operation(part)):
            named.add(op)
    return named


def worth_a_page(store, steps: list[dict], session_id: str | None = None, project: str | None = None) -> dict | None:
    """The turn's first unexpected failure, when it deserves a page — else `None`. ONE decision, for the
    hook and the replay.
    """
    first = None
    for i, s in enumerate(steps):
        f = read(s["name"], s["input"], s["output"], s["failed"], said=s["said"])
        if f is not None:
            first = (i, f)
            break
    if first is None:
        return None
    i, found = first
    later = steps[i + 1:]
    command = str(steps[i]["input"].get("command") or "")
    ops = _operations(command) or {""}          # every operation it RAN; none named ⇒ the empty-op rule
    fix = next((j for j, s in enumerate(later)
                if s["name"] == "Bash" and not s["failed"]
                and any(_does(str(s["input"].get("command") or ""), op) for op in ops)
                and read(s["name"], s["input"], s["output"], False, said=s["said"]) is None), None)
    worked = str(later[fix]["input"].get("command")) if fix is not None else ""
    end = later[fix] if fix is not None else steps[-1]
    calls = (fix + 1) if fix is not None else len(later)
    minutes = _minutes(steps[i]["ts"], end["ts"])
    reps = repeats(store, found.signature, session_id)
    if not (calls >= COST_CALLS or minutes >= COST_MINUTES or reps >= REPEAT_SESSIONS):
        return None
    pages = matches(store.root, found, command, project) if project else []
    if any(_asked_about(s, found, pages) for s in later):
        return None
    # A PAGE THAT EXISTS IS REFINED ONLY WHEN THE TURN HAS SOMETHING TO ADD. Repeats are the reason to SAVE a
    # page; once it exists they are met at every recurrence, after one call (47 of 89 real refine offers, 2 answered).
    # And with no command that worked, the turn found nothing the page could gain.
    if pages and not ((calls >= COST_CALLS or minutes >= COST_MINUTES) and worked):
        return None
    return {"kind": "refine" if pages else "save", "pages": pages, "error": found.error, "signature": found.signature,
            "command": command, "worked": worked, "calls": calls, "minutes": round(minutes, 1), "repeats": reps,
            "step": occurrence(steps[i])}


def occurrence(step: dict) -> str:
    """WHICH failed call this is: the terminal's own id for the call, or, where a terminal gives none, when
    it ran.
    """
    return str(step.get("id") or step.get("ts") or "")


# ── the save, prefilled — offered ONCE (no reminder) ──────────────────────────────────────────

#: Environment phrases that make a failure the BOX's (proposed scope `box`), beside `ENV_EXCEPTIONS`.
_BOX_PHRASES = ("command not found", "permission denied", "connection refused", "failed to connect to bus")


def proposed_scope(command: str, error: str) -> str:
    """The scope proposed for the new page: `host:<h>` when the command addressed a host, `box` for an
    environment error, `""` (the project's) otherwise. A PROPOSAL — the author confirms with `engram
    scope`.
    """
    from engram import keys
    hosts = sorted(keys.addressed_hosts(command))
    if hosts:
        return f"host:{hosts[0]}"
    exc = _EXC.search(error)
    if (exc and exc.group(1) in ENV_EXCEPTIONS) or any(p in error.lower() for p in _BOX_PHRASES):
        return "box"
    return ""


#: the slot of each answering kind that takes *what this turn found*. Every kind `kinds()` names has one,
#: and a test holds that: a call naming a slot its page lacks is refused when used.
REFINE_SLOT = {"gotcha": "fix", "fix": "fix", "command": "caveat", "infra": "answer"}
#: The refine offer's one sentence — a shared constant, because proofs read it (a reworded message orphans its proof).
REFINE_ASK = "If this turn found what the page does not say, add it; if the page was right, nothing is owed."

#: the most characters the offer to save a failure may add AROUND what it quotes (the error, the failed
#: command, the working command). What it quotes is shown whole and is outside this budget.
SAVE_PROMPT_OWN_WORDS = 400


def save_prompt(store, got: dict, session_id: str | None, when: str) -> str:
    """The text of the prefilled save offer: WHY it fired, what engram observed, and the call with only
    `trap` and `fix` left to the agent — engram never writes the lesson.
    """
    import json as _json
    why = (f"{got['calls']} calls" + (f", {got['minutes']:g} min" if got["minutes"] >= 1 else "")
           + (f" · seen in {got['repeats']} other sessions" if got["repeats"] else ""))
    evidence = (f"{when} · session {(session_id or '')[:8]} · failed: `{got['command']}`"
                + (f" · worked: `{got['worked']}`" if got["worked"] else "") + f" · {why}")
    if got["kind"] == "refine":
        # THE CALL IS READY, as the save offer's is (89 real refine offers named a file and were answered 6
        # times). What engram observed is filled in where the page's kind has a place for it; the one thing the turn
        # learned stays the agent's; and nothing is owed when the page was right.
        from engram import schema
        from engram.store import parse_page
        page = got["pages"][0]
        path = store.page_path(page)
        kind = parse_page(path).kind if path else ""
        slot = REFINE_SLOT.get(kind)
        if not slot:
            return ""                                # a kind with no declared slot gets no call it could not use
        slots = {slot: "<what worked here that the page does not say>"}
        if "evidence" in {sl.name for sl in schema.get(kind).slots}:
            slots["evidence"] = evidence
            shown = ""
        else:                                        # no slot for the evidence: shown beside the call, once
            shown = f"\n  {evidence}"
        return (f"engram · [[{page}]] already covers this turn's failure, and it still cost {why}. "
                f"{REFINE_ASK}\n"
                f"  → engram_extend(page={_json.dumps(page, ensure_ascii=False)}, "
                f"slots={_json.dumps(slots, ensure_ascii=False)})" + shown)
    scope = proposed_scope(got["command"], got["error"])
    lines = [f"engram · this turn's failure looks worth a page — {why}",
             f"  → engram_save(kind=\"gotcha\", tell={_json.dumps(got['error'], ensure_ascii=False)}, "
             f"evidence={_json.dumps(evidence, ensure_ascii=False)}, "
             f"trap=\"<what looked fine and was not>\", fix=\"<what to do instead>\")"]
    if scope:
        lines.append(f"  → then: engram scope <the new page> {scope}")
    return "\n".join(lines)


def _is_save(step: dict) -> bool:
    """A save, or an extend (the refine offer's ready call is `engram_extend`, and it answers the offer)."""
    command = str(step["input"].get("command", "")).lstrip()
    return (step["name"] in ("mcp__engram__engram_save", "mcp__engram__engram_extend")
            or command.startswith(("engram save", "engram extend")))


def _pending(store, session_id: str) -> tuple[str, str] | None:
    """The (signature, error) this session was PROMPTED for and has not closed — else `None`. While it is
    pending the same signature is never offered again in this session.
    """
    from engram.chain import Chain
    state: dict = {}
    for e in Chain(store.chain_path(FAILURES_CHAIN)).events(contains=session_id):
        sid, error, _step = _prompt_fields(e.content_hash)
        if sid != session_id:
            continue
        if e.kind == "save-prompt":
            state[e.page] = error
        elif e.kind == "save-closed":
            state.pop(e.page, None)
    return next(iter(state.items()), None)


def _prompt_fields(content: str) -> "tuple[str, str, str]":
    """A `save-prompt` row's (session, error, failed call). Rows written before the third field existed
    carry two.
    """
    sid, error, step = (content.split("\x1f") + ["", ""])[:3]
    return sid, error, step


def _offered(store, session_id: str) -> "set[str]":
    """The failed calls this session was ALREADY offered a save for, answered or not, closed or not."""
    from engram.chain import Chain
    return {step for e in Chain(store.chain_path(FAILURES_CHAIN)).events(contains=session_id)
            if e.kind == "save-prompt" and (f := _prompt_fields(e.content_hash))[0] == session_id and (step := f[2])}


def _refined(store, session_id: str) -> "set[str]":
    """The pages this session was ALREADY offered to refine: one offer per page in a conversation, whatever
    wording of its failure comes next. A refine offer's row carries the page as its fourth field.
    """
    from engram.chain import Chain
    return {f[3] for e in Chain(store.chain_path(FAILURES_CHAIN)).events(contains=session_id)
            if e.kind == "save-prompt" and len(f := e.content_hash.split("\x1f")) > 3 and f[0] == session_id and f[3]}


def _close(chain, signature: str, session_id: str) -> None:
    """The ONE writer of `save-closed`: this session's prompt for `signature` is answered or superseded."""
    chain.append("save-closed", signature, f"{session_id}\x1f")


def turn_end(store, steps: list[dict], session_id: str | None, project: str | None) -> str:
    """The ONE decision at the turn's end: a prefilled save, or nothing, offered once and never repeated as
    a reminder.
    """
    from engram.chain import Chain
    if not session_id:
        return ""
    chain = Chain(store.chain_path(FAILURES_CHAIN))
    pending = _pending(store, session_id)
    if pending and any(_is_save(s) for s in steps):
        _close(chain, pending[0], session_id)
        return ""
    got = worth_a_page(store, steps, session_id, project)
    if got and got["step"] in _offered(store, session_id):
        return ""                                   # this very call was offered before: ONCE, answered or not
    if got and got["kind"] == "refine" and got["pages"][0] in _refined(store, session_id):
        return ""                                   # this page was offered for refine in this conversation
    if got and not (pending and pending[0] == got["signature"]):
        if pending:
            _close(chain, pending[0], session_id)
        when = (steps[0]["ts"] or "")[:10] if steps else ""
        text = save_prompt(store, got, session_id, when)
        if text:                                    # an offer that cannot be made is not recorded as made
            chain.append("save-prompt", got["signature"], f"{session_id}\x1f{got['error']}\x1f{got['step']}"
                         + (f"\x1f{got['pages'][0]}" if got["kind"] == "refine" else ""))
        return text
    return ""
