"""THE FIVE PATTERN MINERS — one per type, all offline, all in the slow lane."""
from __future__ import annotations

from pathlib import Path

from engram import patterns


def mine_path(root: Path, min_evidence: int = 2) -> int:
    """`path` — *this shape of question lands on this engram.* Compiled from `answers` edges."""
    from engram import context as _context
    seen: dict[tuple[str, str], list] = {}
    for node in _context.all_contexts(root):
        for interp in node.interpretations:
            sig = patterns.signature_of(interp.ask)
            if not sig:
                continue
            for engram in interp.answers:
                seen.setdefault((sig, engram), []).append(node.src)
    written = 0
    for (sig, engram), srcs in seen.items():
        if len(srcs) < min_evidence:
            continue
        if patterns.matching(root, "path", {"ask_signature": sig}):
            continue
        patterns.save(root, "path", {"ask_signature": sig},
                      steps=["context.entry"], outcome={"kind": "engram", "name": engram},
                      projects=sorted({s for s in srcs if s}), source="miner:path")
        written += 1
    return written


def mine_command(root: Path) -> int:
    """`command` — *this operation has a canonical wording, and an engram that knows it.*"""
    from engram import commands as _commands
    written = 0
    for key, node in (_commands.read_tree(root) or {}).items():
        engram = (node or {}).get("engram") or ""
        if not engram:
            continue
        if patterns.matching(root, "command", {"command_node": key}):
            continue
        patterns.save(root, "command", {"command_node": key},
                      steps=["commands.lookup"], outcome={"kind": "engram", "name": engram},
                      projects=sorted(set((node or {}).get("projects") or [])), source="miner:command")
        written += 1
    return written


def _bash(events: list[dict]) -> list[tuple[str, int]]:
    """`[(command, exit_code)]` in ORDER. Ordering is the whole point of the next two miners."""
    state = _empty_steps()
    _fold_steps(state, events)
    return _steps(state)


def _empty_steps() -> dict:
    return {"cands": [], "verdicts": {}}


def _fold_steps(state: dict, rows) -> None:
    """`_bash`'s INPUTS, folded — the ONE rule for what a step is. `cands` keeps, in event order, every
    Bash call (`["t", tool_use_id, command]`) and every payload that states its own exit code (`["c",
    command, code]`); `verdicts` keeps each `outcome` by `tool_use_id`, the last one winning. Whether a
    call IS a step is decided only when the steps are read (`_steps`), so a verdict that arrives a tick
    later still counts, and a call that never gets one never does — exactly as a whole read decides it.
    """
    from engram import trace as _trace
    for ev in rows:
        payload = ev.get("payload") or {}
        event = ev.get("event")
        if event == "outcome":
            state["verdicts"][payload.get("tool_use_id")] = bool(payload.get("is_error"))
        elif event == "PostToolUse[Bash]":
            cmd, code = (payload.get("command") or "").strip(), payload.get("exit_code")
            if cmd and isinstance(code, int):
                state["cands"].append(["c", cmd, code])
        elif event == _trace.TOOL and payload.get("tool") == "Bash":
            cmd = str((payload.get("input") or {}).get("command") or "").strip()
            if cmd:
                state["cands"].append(["t", payload.get("tool_use_id"), cmd])


def _steps(state: dict) -> list[tuple[str, int]]:
    """`[(command, exit_code)]` in order, from folded inputs: a call is a step once its verdict is known."""
    v = state["verdicts"]
    out: list[tuple[str, int]] = []
    for c in state["cands"]:
        if c[0] == "c":
            out.append((c[1], c[2]))
        elif c[1] in v:
            out.append((c[2], 1 if v[c[1]] else 0))
    return out


def steps_of(session_id: str) -> list[tuple[str, int]]:
    """One session's steps, folding in only the trace bytes added since the last call."""
    import json
    from engram import paths as _paths
    from engram import trace as _trace
    path = _trace.steps_path_for(session_id)
    state, offset = _empty_steps(), 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        offset = int(doc["offset"])
        state = {"cands": [list(c) for c in doc["cands"]], "verdicts": {k: bool(b) for k, b in doc["verdicts"]}}
    except (OSError, ValueError, KeyError, TypeError):
        state, offset = _empty_steps(), 0          # silent-ok: no summary, or one we cannot trust — read from the start
    end = _trace.each_from(session_id, offset, lambda row: _fold_steps(state, (row,)))
    if end is None and offset:
        state = _empty_steps()                     # the offset is not on this trace's line boundary
        end = _trace.each_from(session_id, 0, lambda row: _fold_steps(state, (row,)))
    if end is None:
        return _steps(state)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # verdicts as PAIRS: a `tool_use_id` of None is a key JSON would turn into the string "null"
        _paths.write_private_atomic(path, json.dumps({"offset": end, "cands": state["cands"],
                                                      "verdicts": list(state["verdicts"].items())}))
    except OSError as exc:                         # a summary we cannot write costs the next read, never an answer
        from engram import logs as _logs
        _logs.swallowed("patterns.miners", "writing the steps summary", exc, advisory=True)
    return _steps(state)


def _operation(key: str) -> str:
    """`git/push/<identifier>/<value>` -> `git/push` — the OPERATION, minus its operands."""
    return "/".join(key.split("/")[:2])


def mine_sequence(root: Path, runs: list[list[tuple[str, int]]], min_evidence: int = 3) -> int:
    """`sequence` — *after this operation, that one usually follows.* A **suggestion**, never an answer."""
    from engram import commands as _commands
    pairs: dict[tuple[str, str], int] = {}
    for run in runs:
        steps = [k for k in (_commands.signature_key(c) for c, code in run if code == 0) if k]
        for a, b in zip(steps, steps[1:]):
            if a != b:
                pairs[(a, b)] = pairs.get((a, b), 0) + 1
    written = 0
    for (ka, kb), n in pairs.items():
        if n < min_evidence or patterns.matching(root, "sequence", {"command_signature": ka}):
            continue
        patterns.save(root, "sequence", {"command_signature": ka}, steps=["commands.lookup"],
                      outcome={"kind": "operation", "name": kb}, source="miner:sequence")
        written += 1
    return written


def retire_undeclared(root: Path) -> int:
    """revoke every pattern whose TYPE the schema no longer declares, and say how many. A type the schema
    does not declare can never fire (`consult` and `matching` read only declared types), so its patterns
    are dead weight a previous build compiled — the 91 `remedy` patterns on the live store when it was
    retired. Revoking is safe: a pattern is derivable scaffolding (`patterns.revoke`), never observed
    evidence.
    """
    n = 0
    for pat in patterns.all_patterns(root):
        if pat.get("type") not in patterns.schema.TYPES and pat.get("id") and patterns.revoke(root, pat["id"]):
            n += 1
    return n


def mine_negative(root: Path, min_silences: int = 3) -> int:
    """`negative` — *this shape of ask has repeatedly produced nothing; stay silent FAST.*"""
    from engram import context as _context
    written = 0
    for node in _context.all_contexts(root):
        for interp in node.interpretations:
            if interp.answers or len(node.attempts or []) < min_silences:
                continue
            sig = patterns.signature_of(interp.ask)
            if not sig or patterns.matching(root, "negative", {"context_signature": sig}):
                continue
            patterns.save(root, "negative", {"context_signature": sig}, steps=["context.entry"],
                          outcome={"kind": "silence", "name": "silence"},
                          projects=[node.src] if node.src else [], source="miner:negative")
            written += 1
    return written


def revoke_negatives(root: Path) -> int:
    """🚨 **A `negative` dies the INSTANT its guard is contradicted — by EVENT, never by decay.**."""
    from engram import context as _context
    answered = {patterns.signature_of(i.ask)
                for n in _context.all_contexts(root) for i in n.interpretations if i.answers}
    answered.discard("")
    revoked = 0
    for pat in patterns.all_patterns(root):
        if pat.get("type") != "negative":
            continue
        if (pat.get("guard") or {}).get("context_signature") in answered:
            if patterns.revoke(root, pat["id"]):
                revoked += 1
    return revoked


def _all_steps() -> list[list[tuple[str, int]]]:
    """One step list PER SESSION — never flattened (see `mine_sequence`), each folded from only what is
    new. It read every trace whole and held them all at once: 1,007 MB, the slow tick's peak.
    """
    from engram import trace as _trace
    d = _trace.trace_dir()
    if not d.exists():
        return []
    return [steps_of(f.stem) for f in sorted(d.glob("*.jsonl"))]


#: Order matters for one pair only: **revocation runs LAST**, so a `negative` written this same pass
#: by a miner reading stale state is contradicted before it can ever fire.
def mine_all(root: Path, events: list[dict] | None = None) -> dict[str, int]:
    """Run the four miners, then revoke — and retire any pattern of an undeclared type. `events` is the
    session trace the caller ALREADY read.
    """
    from engram import logs as _logs
    # A caller with ONE session's events passes them flat; `mine_all` wraps rather than making every
    # caller know the run-list shape.
    runs = ([_bash(events)] if events is not None else _all_steps())
    out: dict[str, int] = {}
    for name, fn in (("path", lambda r: mine_path(r)), ("command", lambda r: mine_command(r)),
                     ("sequence", lambda r: mine_sequence(r, runs)),
                     ("negative", lambda r: mine_negative(r)),
                     ("revoked", lambda r: revoke_negatives(r)),
                     ("retired", lambda r: retire_undeclared(r))):
        try:
            out[name] = fn(root)
        except Exception as exc:
            # A miner that throws must not take the other four down with it — but it is LOGGED, never
            # swallowed into a zero, or a permanently-broken miner reads exactly like a quiet corpus.
            _logs.swallowed("patterns.miners", f"mining {name} patterns", exc)
            out[name] = -1
    return out
