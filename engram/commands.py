"""THE COMMAND SIGNATURE and the derived COMMAND TREE."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

_NAVIGATION = frozenset({"cd", "pushd", "popd", "export", "source", ".", "set", "unset"})

_ANNOUNCEMENT = frozenset({"echo", "printf", "true", "false", ":", "date"})

#: Interpreters: the operation is the SCRIPT they run, not the interpreter. `bash scripts/manage.sh
#: restart` is an operation on `manage.sh`: its signature is `(manage.sh, restart)`.
_INTERPRETERS = frozenset({"bash", "sh", "zsh", "dash", "python", "python3", "node", "ruby", "perl",
                           "env", "sudo", "time", "nohup", "xargs"})

WRAPPERS = frozenset({"sudo", "timeout", "nice", "env", "setsid", "nohup", "ionice", "stdbuf",
                      "time", "command", "xargs", "doas"})   # the advisor's search parser reads this set too (`advise/core.py`)
WRAPPER_VALUE = re.compile(r"\d+(\.\d+)?[smhd]?")

#: A redirection or a bare shell operator. Never an argument.
_SHELL_NOISE = re.compile(r"^(?:\d*[<>]&?\d*|[<>]{1,2}|&{1,2}|;|\|{1,2})$")

#: `VAR=value` — an environment prefix. Shell syntax, never the operation.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

#: Operand SHAPES — facts about strings, true in any domain.
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?[a-z%]{0,3}$", re.I)
#: A FILENAME — a dot followed by a short alphanumeric extension. Checked before `_IDENTIFIER`,
#: because `a.png` is a path with no slash in it and misreading it as a bare word made `convert
#: a.png a.jpg` and `convert b.png b.jpg` two different operations (they are one).
_FILENAME = re.compile(r"^[^/\s]+\.[A-Za-z0-9]{1,5}$")
#: A BARE WORD — what a subcommand looks like. No dot, no slash: `add`, `restart`, `my-branch`.
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")

PATH, URL, NUMBER, IDENTIFIER, VALUE = "<path>", "<url>", "<number>", "<identifier>", "<value>"


def shape_of(token: str) -> str:
    """The operand's SHAPE. A fact about the string, never about the domain."""
    if _URL.match(token):
        return URL
    # NUMBER before FILENAME: `-3.5` satisfies the filename pattern (`-3` + `.` + `5`) and a number
    # is not a file. Order is the whole discrimination here, so it is stated rather than incidental.
    if _NUMBER.match(token):
        return NUMBER
    if "/" in token or token.startswith("~") or token.startswith(".") or _FILENAME.match(token):
        return PATH
    if _IDENTIFIER.match(token):
        return IDENTIFIER
    return VALUE


#: The operators that end one simple command and start the next, longest first. A lone `&` is not one here: on this
#: box it is `2>&1` and `&>` far more than a background job, and both are redirections inside one command.
_SEPARATORS = ("&&", "||", "|&", ";", "|", "\n")


#: A heredoc's opening: `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"` — never `<<<` (a here-string has no body).
_HEREDOC = re.compile(r"(?<!<)<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def without_heredoc_bodies(command: str) -> str:
    """`command` with every heredoc BODY and its closing delimiter removed. A body is data on stdin, not
    commands: split as commands it yielded parts like `hi` and `EOF`, named operations an unrelated
    later heredoc also "performs". The opening line stays (it is the command). `<<-` allows the
    delimiter to be tab-indented.
    """
    out: list[str] = []
    pending: list[tuple[str, bool]] = []                 # (delimiter, dash) — the bodies this line opened, in order
    for line in command.split("\n"):
        if pending:
            word, dash = pending[0]
            if (line.lstrip("\t") if dash else line) == word:
                pending.pop(0)
            continue
        out.append(line)
        pending.extend((m.group(3), m.group(1) == "-") for m in _HEREDOC.finditer(line))
    return "\n".join(out)


def simple_commands(command: str, *, bodies: bool = True) -> list[tuple[str, str]]:
    """`command` cut into its SIMPLE commands: `[(the operator before it, its text), …]`, the first
    operator `""`.
    """
    if not bodies:
        command = without_heredoc_bodies(command)
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    op, quote, depth, i, n = "", "", 0, 0, len(command)
    while i < n:
        c = command[i]
        if quote == "'":                                   # single quotes: everything literal, even a backslash
            quote = "" if c == "'" else quote
            buf.append(c)
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.append(command[i:i + 2])
            i += 2
            continue
        if quote:                                          # double quotes or backticks
            quote = "" if c == quote else quote
            buf.append(c)
            i += 1
            continue
        if c in "'\"`":
            quote = c
        elif command.startswith("$(", i):
            depth += 1
            buf.append("$(")
            i += 2
            continue
        elif depth and c in "()":
            depth += 1 if c == "(" else -1
        elif not depth:
            sep = next((s for s in _SEPARATORS if command.startswith(s, i)), "")
            if sep:
                out.append((op, "".join(buf).strip()))
                buf, op = [], "|" if sep == "|&" else sep
                i += len(sep)
                continue
        buf.append(c)
        i += 1
    out.append((op, "".join(buf).strip()))
    return [(o, t) for o, t in out if t]


def _from_binary(segment: str) -> list[str]:
    """`segment`'s tokens FROM ITS BINARY ON — `[]` when it runs nothing (a bare `S=/x`, a lone wrapper)."""
    try:
        tokens = shlex.split(segment)
    except ValueError:                     # unbalanced quotes — a real thing people type
        tokens = segment.split()
    tokens = [t for t in tokens if not _SHELL_NOISE.match(t)]

    idx = 0
    while idx < len(tokens):
        if tokens[idx].split("/")[-1] in WRAPPERS:
            idx += 1                       # a wrapper and its own options/values are not the operation
            while idx < len(tokens) and (tokens[idx].startswith("-") or WRAPPER_VALUE.fullmatch(tokens[idx])):
                idx += 1
            continue
        if not (tokens[idx].split("/")[-1] in _INTERPRETERS
                or tokens[idx].startswith("-")
                or _ASSIGNMENT.match(tokens[idx])):
            break
        idx += 1
    return tokens[idx:]


def _operative_segment(command: str) -> str:
    """The part of `command` that DOES something — navigation skipped, plumbing dropped."""
    text = (command or "").strip()
    if "<<" in text or text.lstrip().startswith("#"):
        return ""                          # a heredoc or a comment is not an operation
    return _first_work(text)


def _first_work(text: str) -> str:
    """The first simple command of `text` that runs something — navigation, labels, plumbing and bare
    assignments skipped. No heredoc rule: that is the MINER's (`_operative_segment`), and the turn-end
    failure check must still see an ssh command whose REMOTE side is a heredoc script.
    """
    for op, part in simple_commands(text):
        if op == "|" or part.startswith("#"):
            continue                       # downstream of a pipe is plumbing; a comment runs nothing
        if part.split()[0].split("/")[-1] in _NAVIGATION | _ANNOUNCEMENT:
            continue                       # a move or a label, not an operation — keep looking
        if not _from_binary(part):
            continue                       # `S=/x` alone runs nothing — the work comes after it
        return part
    return ""


def operation_words(command: str) -> list[str]:
    """Where a command's work STARTS, as tokens from its binary on — the walk `signature` names, and the
    one the turn-end failure check reads an ssh command's host and remote command from
    (`failure._operation`), so the two cannot disagree on it. Unlike `signature` it does not veto a
    heredoc: an ad-hoc script is never MINED, yet `ssh h '… <<EOF …'` is still an ssh command whose
    remote operation that check must compare.
    """
    return _from_binary(_first_work((command or "").strip()))


def signature(command: str) -> tuple[str, ...]:
    """`(binary, subcommand?, *operand shapes)` — the ordered identity of an operation."""
    tokens = _from_binary(_operative_segment(command))
    if not tokens:
        return ()
    binary = tokens[0].split("/")[-1]
    rest = [t for t in tokens[1:] if not t.startswith("-")]

    # The subcommand: the next bare word, if there is one. A binary WITHOUT subcommands simply has an
    # operand here instead, and nothing has to know which family it belongs to — the shape decides.
    out = [binary]
    # A SUBCOMMAND is a bare word. `a.png` is a filename, not a verb — the SHAPE decides, so no list
    # of "binaries that take subcommands" is ever needed (the branch simply stays shallow).
    if rest and shape_of(rest[0]) == IDENTIFIER:
        out.append(rest[0])
        rest = rest[1:]
    out.extend(shape_of(t) for t in rest)
    return tuple(out)


def signature_key(command: str) -> str:
    """The signature as one comparable string — `git/add/<path>`. The command-tree node id."""
    return "/".join(signature(command))


def page_signature(page) -> str:
    """A page's command-tree key: its `run` slot's `signature_key`, or `""` for a page that is not a
    `command` or routes nothing. 🔑 THE ONE DEFINITION: the index build captures it where the page is
    PARSED and its ledger row carries it, so a build re-reads no unchanged command page (328 bodies read
    twice per build, 0.8 s, before).
    """
    if page.kind != "command":
        return ""
    from engram import schema
    run = (schema.parse_slots("command", page.body) or {}).get("run", "").strip()
    return signature_key(run)


# ── THE DERIVED TREE ──────────────────────────────────────────────────────────────────

INDEX_NAME = "index-commands.md"

#: a node is scoped to the project it was observed in, and GENERALISES at this many.
#: `>=2` is one-vs-more-than-one, a natural boundary rather than a value picked from our distribution.
GENERALISE_AT = 2


def index_path(root) -> "Path":
    from pathlib import Path as _P
    return _P(root) / INDEX_NAME


def build_tree(store, pages=None, signatures: "dict[str, str] | None" = None) -> dict:
    """`{signature_key: {"engram": name, "projects": [...], "generalised": bool}}`, written to disk."""
    tree: dict[str, dict] = {}
    # `pages` is the rebuild's own walk; walking again here cost a second full pass (5.25 s on 5,413 pages).
    for page in (store.pages() if pages is None else pages):
        if page.kind != "command":
            continue
        # the build's `{file name: signature}`, captured at parse; a caller outside the build parses here
        key = signatures[page.path.name] if signatures is not None and page.path is not None \
            and page.path.name in signatures else page_signature(page)
        if not key:
            continue                       # no run slot, or pure plumbing — nothing to route
        node = tree.setdefault(key, {"engram": page.name, "projects": []})
        for proj in page.projects or []:
            if proj not in node["projects"]:
                node["projects"].append(proj)
    for node in tree.values():
        node["generalised"] = len(node["projects"]) >= GENERALISE_AT
    _write_index(store.root, tree)
    return tree


def _write_index(root, tree: dict) -> None:
    lines = ["# Engram index — commands (DERIVED, disposable; operation signature -> leaf engram)",
             "#",
             "# binary/subcommand/<operand shapes>  ->  the command engram that knows it.",
             "# `*` marks a node GENERALISED across >=2 projects.", ""]
    for key in sorted(tree):
        n = tree[key]
        mark = "*" if n.get("generalised") else " "
        lines.append(f"{mark} {key}\t[[{n['engram']}]]\t{','.join(n.get('projects') or [])}")
    p = index_path(root)
    from engram.paths import atomic_write
    atomic_write(p, "\n".join(lines) + "\n")       # concurrent SessionStart hooks both rebuild this


def join_tree(root, page_name: str, run: str, project: str = "") -> bool:
    """Add ONE command page to the derived tree. Returns whether the tree changed."""
    key = signature_key(run)
    if not key:
        return False
    tree = read_tree(root)
    node = tree.get(key)
    if node and node.get("engram") and node["engram"] != page_name:
        return False                       # the signature already routes somewhere; leave it
    projects = sorted(set((node or {}).get("projects") or []) | ({project} if project else set()))
    tree[key] = {"engram": page_name, "projects": projects,
                 "generalised": len(projects) >= 2}
    _write_index(root, tree)
    return True


REFUSAL_CHAIN = "refusal"
REFUSED_KIND = "command-retired"


def record_refusal(root, sig: str, reason: str) -> None:
    """Seal *this signature was retired without producing a page* — the fact `mine()` must consult."""
    from engram import secrets as _secrets
    from engram.chain import Chain, content_hash
    from engram.store import Store
    Chain(Store(root).chain_path(REFUSAL_CHAIN)).append(
        REFUSED_KIND, sig, content_hash(_secrets.redact(reason or "")[0]))


def refused(root) -> dict[str, str]:
    """`{signature: when}` for every signature the drain retired — the producer's other question."""
    from engram.chain import Chain
    from engram.store import Store
    return {e.page: e.ts
            for e in Chain(Store(root).chain_path(REFUSAL_CHAIN)).events()
            if e.kind == REFUSED_KIND}


def read_tree(root) -> dict:
    """The tree back off disk. `{}` when absent — it is DERIVED, so a miss is a rebuild, not an error."""
    p = index_path(root)
    if not p.exists():
        return {}
    out: dict[str, dict] = {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        mark, _, rest = line.partition(" ")
        # ⚠️ `.strip()` matters: a non-generalised row is written with a SPACE marker, so the split
        # leaves a leading space on the key and every lookup misses. Caught by the first live lookup
        # returning "" against a tree that plainly contained the node.
        parts = [x.strip() for x in rest.split("\t")]
        if len(parts) < 2:
            continue
        out[parts[0]] = {"engram": parts[1].strip("[]"),
                         "projects": [p for p in (parts[2].split(",") if len(parts) > 2 else []) if p],
                         "generalised": mark == "*"}
    return out


def lookup(root, command: str, project: str = "") -> str:
    """The engram that knows this operation, or `""` — **the DEEPEST node with evidence wins**."""
    tree = read_tree(root)
    if not tree:
        return ""
    sig = signature(command)
    # Descend: try the full signature, then progressively shallower prefixes. The first (deepest) hit
    # that this project may see wins.
    for depth in range(len(sig), 0, -1):
        node = tree.get("/".join(sig[:depth]))
        if not node:
            continue
        if node.get("generalised") or not project or project in (node.get("projects") or []):
            return node["engram"]
    return ""


def trajectories(events: list[dict]) -> dict:
    """`{signature: {failures, wordings, canonical}}` — the OUTCOME ORACLE over a session's trace."""
    return fold({}, events)


def fold(out: dict, events: list[dict]) -> dict:
    """Add `events` to a trajectory map and return it — the ONE aggregation. `trajectories` is a fold from
    empty; `fold_outcomes` folds each cycle's new transcript bytes into a kept summary.
    """
    for ev in events:
        if ev.get("event") != "PostToolUse[Bash]":
            continue
        payload = ev.get("payload") or {}
        cmd, code = (payload.get("command") or "").strip(), payload.get("exit_code")
        if not cmd or not isinstance(code, int):
            continue                       # an unknown outcome is not evidence — never assume success
        key = signature_key(cmd)
        if not key:
            continue
        node = out.setdefault(key, {"failures": 0, "wordings": set(), "canonical": "", "codes": set()})
        node["wordings"].add(cmd)
        if code == 0:
            node["canonical"] = _operative_segment(cmd) or cmd
        else:
            node["failures"] += 1
            node["codes"].add(code)
    return out


def summary_path_for(session_id: str):
    """Where `fold_outcomes` keeps a session's mining summary — `trace.mining_summary_path_for`, the one
    home.
    """
    from engram import trace as _trace
    return _trace.mining_summary_path_for(session_id)


def _as_events(pairs) -> list[dict]:
    return [{"event": "PostToolUse[Bash]", "payload": {"command": c, "exit_code": 1 if failed else 0}}
            for c, failed in pairs]


def _to_json(traj: dict) -> dict:
    return {k: {"failures": v["failures"], "wordings": sorted(v["wordings"]), "canonical": v["canonical"],
                "codes": sorted(v["codes"])} for k, v in traj.items()}


def _from_json(doc: dict) -> dict:
    return {k: {"failures": int(v["failures"]), "wordings": set(v["wordings"]), "canonical": v["canonical"],
                "codes": set(v["codes"])} for k, v in doc.items()}


#: How much of a transcript is mined before what it gave is written down. Memory hardly depends on
#: it (the records are streamed, only a piece's commands are held); it is how much a lane ended in the middle has to
#: read again.
MINING_PIECE_BYTES = 16 * 1024 * 1024


def fold_outcomes(root, session_id: str, terminal: str | None = None) -> dict | None:
    """The session's trajectory map, folding in only the transcript bytes added since the last call."""
    import json as _json
    from engram import paths as _paths
    from engram import session as _session
    from engram.advise import adapters
    from engram.chain import Chain
    from engram.store import Store
    alias = _session.alias_of(Chain(Store(root).chain_path("session")), session_id) or session_id
    adapter = adapters.get(terminal)
    transcript = adapter.transcript_for(alias) if hasattr(adapter, "transcript_for") else None
    if transcript is None:
        return None
    path = summary_path_for(session_id)
    offset, traj, waiting = 0, {}, {}
    try:
        doc = _json.loads(path.read_text(encoding="utf-8"))
        offset, traj, waiting = int(doc["offset"]), _from_json(doc["traj"]), dict(doc["waiting"])
        # ONE check covers every untrustworthy offset: past the end reads b"", off a line boundary reads another
        # byte, and a negative one cannot be sought (OSError). A separate past-the-end test survived its sabotage.
        if offset:
            with Path(transcript).open("rb") as fh:
                fh.seek(offset - 1)
                if fh.read(1) != b"\n":
                    raise ValueError("offset past the end or off a line boundary")
    except (OSError, ValueError, KeyError, TypeError):
        offset, traj, waiting = 0, {}, {}           # silent-ok: no summary, or one we cannot trust — read from the start
    more = True
    while more:
        got = adapter.command_outcomes_since(alias, offset, waiting, max_bytes=MINING_PIECE_BYTES)
        if got is None:
            return None
        pairs, end, waiting = got
        fold(traj, _as_events(pairs))
        more = end - offset >= MINING_PIECE_BYTES       # a shorter piece is the last one
        offset = end
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _paths.atomic_write(path, _json.dumps({"offset": end, "traj": _to_json(traj), "waiting": waiting}),
                                private=True)
        except OSError as exc:                       # a summary we cannot write costs the next read, never an answer
            from engram import logs as _logs
            _logs.swallowed("commands", "writing the mining summary", exc, advisory=True)
    view = _from_json(_to_json(traj))
    return fold(view, _as_events([(c, False) for c in waiting.values()]))


def priority(node: dict) -> int:
    """`distinct wordings x recorded failures` — what candidates are ranked by."""
    return len(node["wordings"]) * node["failures"]


UNAVAILABLE = -1


def outcome_events(session_id: str, terminal: str | None = None, *,
                   root: Path) -> list[dict] | None:
    """Trajectory input for one session from its terminal adapter. `None` = this terminal cannot say."""
    from engram.advise import adapters
    from engram.chain import Chain
    from engram.store import Store
    from engram import session as _session
    # An id this chain has never seen passes through unchanged: that is today's behaviour, and the
    # glob is itself the check. Only a KNOWN session is translated.
    alias = _session.alias_of(Chain(Store(root).chain_path("session")), session_id)
    pairs = adapters.get(terminal).command_outcomes(alias or session_id)
    if pairs is None:
        return None
    return [{"event": "PostToolUse[Bash]", "payload": {"command": c, "exit_code": 1 if failed else 0}}
            for c, failed in pairs]


def mine(root, events: list[dict], project: str = "") -> int:
    """Queue a `command-candidate` for every repaired operation this trace shows. Returns how many."""
    return mine_trajectories(root, trajectories(events), project=project)


def mine_trajectories(root, traj: dict, project: str = "") -> int:
    """`mine`, from a trajectory map already built — what the fast lane hands over from `fold_outcomes`."""
    from engram import queue as _queue
    queued = 0
    _refused = refused(root)
    for sig, node in traj.items():
        if not node["failures"] or not node["canonical"]:
            continue                       # never failed, or never recovered — not a repair
        if lookup(root, node["canonical"], project=project):
            continue                       # an engram already knows this operation
        if sig in _refused:
            continue                       # the drain retired it; a page can never exist
        rid = _queue.enqueue(
            _queue.COMMAND_CANDIDATE, {"kind": "command", "id": sig},
            problem=node["canonical"],
            before_context=" | ".join(sorted(node["wordings"] - {node["canonical"]})[:5]),
            project=project)
        if rid:
            queued += 1
    return queued


DRAFT_PROMPT = """You are naming a shell operation that a developer had to retry before it worked.

The wording that SUCCEEDED (do not alter it):
{canonical}

Wordings that FAILED first:
{failed}

Reply with exactly two lines, no preamble:
INTENT: <what they were trying to do, in plain words, under 12 words>
CAVEAT: <a trap that would bite ANYONE running this — a flag whose absence silently changes the result, a wrong default, an ordering that matters. One sentence. Write NONE if the first attempt merely had a typo, the wrong name/path/repo, or a stale value: an operator slip is not knowledge, and a page describing one is corpus noise.>
"""


class Unjudged(RuntimeError):
    """The drafter was never able to judge this candidate — an OUTAGE, never a verdict."""


def draft(root, record: dict, llm_fn, project: str = "") -> str:
    """Turn a `command-candidate` into a `command` engram. Returns the page name, or `""`."""
    canonical = (record.get("problem") or "").strip()
    if not canonical or lookup(root, canonical, project=project):
        return ""
    intent, caveat, judged = "", "", False
    try:
        reply = llm_fn(DRAFT_PROMPT.format(canonical=canonical,
                                           failed=record.get("before_context") or "(none recorded)"),
                         "command")
    except Exception as exc:
        # NOT swallowed. An outage is not a verdict, and reporting it as one is what turned
        # every unreachable model into a page whose `why` was the command restated.
        raise Unjudged(f"the drafter could not be reached: {exc}") from exc
    for line in (reply or "").splitlines():
        if line.upper().startswith("INTENT:"):
            intent = line.split(":", 1)[1].strip()
        elif line.upper().startswith("CAVEAT:"):
            caveat = line.split(":", 1)[1].strip()
            judged = True                      # ← the VERDICT arrived, whatever it says
    if not judged:
        raise Unjudged("the drafter returned no CAVEAT line — no verdict was obtained")
    if caveat.upper() in ("NONE", "N/A"):
        return ""

    from engram import procedural
    # The record's project wins: `draft` runs in the DAEMON, so an unset project here cannot be
    # recovered from the environment — `procedural` now refuses rather than guessing.
    page = procedural.record_command(root, canonical, why=intent or canonical, caveat=caveat,
                                     project=project or record.get("project") or None, writer="producer")
        # the page joins the tree the NEXT dedup reads. Without this the guard above is
    # correct and BLIND at the same time — `lookup` cannot see a page written moments earlier in the
    # same drain cycle, which is how 47% of the command corpus became near-duplicates.
    if page:
        join_tree(root, page.stem, canonical, project=project)
    return page.stem if page else ""
