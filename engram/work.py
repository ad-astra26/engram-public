"""The shared work ledger — active per-session claims + contention across parallel sessions."""
from __future__ import annotations
import time

from dataclasses import dataclass

from engram import paths as _paths

from .chain import Chain

_SEP = "\x1e"


@dataclass(frozen=True)
class WorkClaim:
    session: str
    project: str
    subsystem: str
    claim: str


def _words(text: str) -> str:
    """What somebody wrote, as it may be sealed: a chain is never rewritten, so a credential must not reach
    it. Only ever the WORDS of a row. Its project, path and session are names other rows are matched by.
    """
    from engram import secrets
    return secrets.redact(text)[0] if text else text


def encode_claim(sid: str, project: str, claim: str) -> str:
    return _SEP.join([sid, project, _words(claim)])


#: The version of the claims fold's step — a new one refuses every checkpoint the old step wrote (`Chain.fold`).
_CLAIMS_FOLD = "1"


def _claims_step(state: dict, e) -> dict:
    """`{subsystem sid: [project, claim]}` — latest event wins per `(subsystem, session)`."""
    if e.kind == "work-claim":
        parts = e.content_hash.split(_SEP)
        if len(parts) == 3:                     # a malformed row is skipped — never crash the coordination read
            sid, project, claim = parts
            state[f"{e.page}{_SEP}{sid}"] = [project, claim]
    elif e.kind == "work-release":
        state.pop(f"{e.page}{_SEP}{e.content_hash}", None)   # released ⇒ no longer active
    return state


def active_claims(work_chain: Chain, open_sessions: dict[str, str],
                  owner_of: dict[str, str] | None = None) -> list[WorkClaim]:
    """Every live claim. ``open_sessions`` = ``{session_id: project}`` for sessions with no close."""
    latest = work_chain.fold(work_chain.fold_checkpoint("work-active-claims"), _CLAIMS_FOLD, dict, _claims_step)
    owners = owner_of or {}
    live: dict[tuple[str, str], WorkClaim] = {}
    # a claim stamped with a name merged into another is READ under the one that survived, AFTER the fold
    # (whose checkpoint keeps what was sealed): contention is grouped by project.
    from engram import projects as _projects
    from engram.store import Store as _Store
    names = _projects.merged_into(_Store.root_of_chain(work_chain.path))
    for key, (project, claim) in latest.items():
        subsystem, _, sid = key.rpartition(_SEP)
        wc = WorkClaim(sid, names.get(project, project), subsystem, claim)
        owner = owners.get(wc.session, wc.session)
        if owner in open_sessions:
            live[(wc.subsystem, owner)] = WorkClaim(owner, wc.project, wc.subsystem, wc.claim)
    return list(live.values())


_FIRST_LINE_FOLD = "1"


def _first_line_step(state: dict, e, pos) -> dict:
    """`{session: where its first claim or completion starts}` — set once per session, never moved."""
    if e.kind in ("work-claim", DONE_KIND):
        sid = str(e.content_hash or "").split(_SEP)[0]
        if sid and sid not in state:
            state[sid] = pos
    return state


def _lines_of(work_chain: Chain, sid: str) -> list:
    """The chain lines that can be THIS session's claims or completions — read from its first one."""
    if len(work_chain._device_files()) != 1:
        return work_chain.events(contains=sid)
    first = work_chain.fold(work_chain.fold_checkpoint("work-first-line"), _FIRST_LINE_FOLD, dict,
                            _first_line_step, positions=True)
    if sid not in first:
        return []
    return work_chain.events(contains=sid, start=first[sid])


def claims_of(work_chain: Chain, sid: str) -> list[WorkClaim]:
    """Every ``work-claim`` THIS session made — raw events, oldest first, not latest-wins."""
    out: list[WorkClaim] = []
    # Only lines holding this session's id are parsed, read from the session's first line.
    for e in _lines_of(work_chain, sid):
        if e.kind != "work-claim" or not e.page:
            continue
        parts = str(e.content_hash or "").split(_SEP)
        if len(parts) != 3:
            continue                            # malformed row — never crash a coordination read
        owner, project, claim = parts
        if owner == sid:
            out.append(WorkClaim(owner, project, e.page, claim))
    return out


@dataclass(frozen=True)
class Footprint:
    paths: frozenset[str]
    source: str
    complete: bool


#: The claim text each source writes, so the LEDGER itself says which one produced a row. The git
#: wording is unchanged since the first `git status` claim, on purpose: 1,651 historical claims carry it, and
#: re-wording it would make old and new rows look like different things when they are not.
SOURCE_LABEL = {"git": "auto (git status)", "tool-calls": "auto (tool call)",
                "tool-edit": "auto (tool edit)",
                # what `git status` showed when the session OPENED: held on the ledger, where another session
                # sees it, and NOT evidence that this session changed anything (`records_a_modification`).
                "git-open": "auto (git status at open)"}
#: Every label of a claim that came from `git status`, whenever it was made. A reader asking *"is this a git claim?"*
#: (the shared-checkout rule, the session card) asks THIS set — the label made at open is the same source.
GIT_LABELS = frozenset({SOURCE_LABEL["git"], SOURCE_LABEL["git-open"]})
#: The hook event at which a session opens. ⚠️ The host fires it AGAIN after a compaction and on a resume, so the
#: event alone never says *opening* — `first_footprint_read` does, a correction made the day this shipped.
OPEN_EVENT = "SessionStart"

WRITING_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})


def footprint(base: str, hook: dict | None = None) -> Footprint:
    """What is this session touching, from the best source available HERE."""
    import subprocess
    from pathlib import Path as _P

    root = _P(base)
    r = subprocess.run(["git", "-C", base, "status", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode == 0:
        from engram.cli import _git_touched_paths
        return Footprint(frozenset(_git_touched_paths(r.stdout)), "git", True)

    # No repo here. Fall back to what this session did through a tool.
    paths: set[str] = set()
    raw = ((hook or {}).get("tool_input") or {})
    if isinstance(raw, dict):
        for key in ("file_path", "notebook_path"):
            f = raw.get(key)
            if not f:
                continue
            try:
                # ⚠️ RELATIVE to the working root, and only INSIDE it. An absolute path from another
                # tree would claim a subsystem in someone else's project under this project's name.
                rel = _P(str(f)).resolve().relative_to(root.resolve())
            except (ValueError, OSError):
                continue                # silent-ok: outside this root is not this session's footprint
            paths.add(str(rel))
    wrote = str((hook or {}).get("tool_name") or "") in WRITING_TOOLS
    # ⚠️ INCOMPLETE either way: one tool call reports ONE file, so `cmd_work_auto` must never release
    # from its absence. The source says WHAT KIND of touch it was, never how much of it we can see.
    return Footprint(frozenset(paths), "tool-edit" if wrote else "tool-calls", False)


def written_path(base: str, hook: dict | None) -> str:
    """The repo-relative path the tool call in `hook` WROTE, as `git status` spells it — or `""`."""
    import subprocess
    from pathlib import Path as _P

    hook = hook or {}
    raw = hook.get("tool_input") or {}
    if str(hook.get("tool_name") or "") not in WRITING_TOOLS or not isinstance(raw, dict):
        return ""
    f = raw.get("file_path") or raw.get("notebook_path")
    if not f:
        return ""
    top = subprocess.run(["git", "-C", base, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if top.returncode != 0 or not top.stdout.strip():
        return ""
    try:
        return _P(str(f)).resolve().relative_to(_P(top.stdout.strip()).resolve()).as_posix()
    except (ValueError, OSError):
        return ""                       # silent-ok: outside this repository is not a path its status names


INTENT_VERBS = ("editing", "reading", "blocking", "reviewing", "refactoring", "deleting")


def claim_verb(claim: str) -> str:
    """The declared intent verb, or `""` if the claim is plain prose."""
    first = (claim or "").strip().split(" ", 1)[0].strip(":,.").lower()
    return first if first in INTENT_VERBS else ""


def has_declared_intent(claim: str) -> bool:
    """Did a HUMAN (or the agent) say why, as opposed to `work-auto` recording a footprint?"""
    text = (claim or "").strip()
    return bool(text) and text not in set(SOURCE_LABEL.values())


def records_a_modification(claim: str) -> bool:
    """Did this automatic claim come from a real DIFF, or merely from a file being touched?"""
    return (claim or "").strip() in {SOURCE_LABEL["git"], SOURCE_LABEL["tool-edit"]}


def needs_scope_nudge(work_chain: Chain, sid: str, project: str) -> bool:
    """Is this session touching things WITHOUT having said why?"""
    mine = [c for c in active_claims(work_chain, {sid: project}) if c.session == sid]
    return bool(mine) and not any(has_declared_intent(c.claim) for c in mine)


# ── WHAT MOVED UNDER ME ───────────────────────────────────────────────────────────────────

HEAD_KIND = "work-head"


@dataclass(frozen=True)
class Moved:
    session: str
    subsystem: str
    repo: str
    from_sha: str
    to_sha: str


#: The version of the heads fold's step — a new one refuses every checkpoint the old step wrote (`Chain.fold`).
_HEADS_FOLD = "1"


def _heads_step(state: dict, e) -> dict:
    """`{sid: [[repo, sha], …]}` — ONE entry per repo, in the order each repo was LAST recorded."""
    if e.kind != HEAD_KIND:
        return state
    parts = (e.content_hash or "").split(_SEP)
    if len(parts) != 3:
        return state                            # a malformed row is skipped — never crash the coordination read
    sid, repo, sha = parts
    state[sid] = [pair for pair in state.get(sid, []) if pair[0] != repo] + [[repo, sha]]
    return state


def _heads(work_chain: Chain) -> dict[str, list[list[str]]]:
    """`{sid: [[repo, sha], …]}` — each session's last recorded head per repo, in the order last recorded."""
    return work_chain.fold(work_chain.fold_checkpoint("work-heads"), _HEADS_FOLD, dict, _heads_step)


def record_head(work_chain: Chain, sid: str, project: str, repo: str, sha: str, at: str = "") -> bool:
    """Seal this session's repo head — **only when it CHANGED**. Returns whether anything was written."""
    if not (sid and repo and sha):
        return False
    prior = _heads(work_chain).get(sid) or []
    if prior and list(prior[-1]) == [repo, sha]:
        return False
    work_chain.append(HEAD_KIND, project, _SEP.join([sid, repo, sha]), at)
    return True


def first_footprint_read(work_chain: Chain, sid: str) -> bool:
    """Whether this session's footprint has NEVER been read: it has recorded no repo head and has no claim."""
    return not head_of(work_chain, sid) and not claims_of(work_chain, sid)


def head_of(work_chain: Chain, sid: str) -> str:
    """The last repo head this session recorded, or `""` if it has never recorded one."""
    entries = _heads(work_chain).get(sid) or []
    return entries[-1][1] if entries else ""


def has_repository(work_chain: Chain, sid: str) -> bool:
    """Whether THIS SESSION's own sealed record shows a repository with a commit boundary."""
    return bool(head_of(work_chain, sid)) or any(d.source == SOURCE_COMMIT for d in done_of(work_chain, sid))


def moved_under(work_chain: Chain, sid: str, open_sessions: dict[str, str],
                owner_of: dict[str, str] | None = None) -> list[Moved]:
    """What another LIVE session's commits touched, among the subsystems THIS session holds."""
    import subprocess

    mine = {c.subsystem for c in active_claims(work_chain, open_sessions, owner_of) if c.session == sid}
    if not mine:
        return []
    heads = _heads(work_chain)

    seen: dict[str, str] = {}
    for repo, sha in heads.get(sid, []):
        seen[repo] = sha                                     # last head THIS session observed, per repo
    if not seen:
        return []

    out: list[Moved] = []
    for other, entries in heads.items():
        if other not in open_sessions or not entries:
            continue
        repo, theirs = entries[-1]
        was = seen.get(repo)
        if not was or was == theirs:
            continue
        r = subprocess.run(["git", "-C", repo, "diff", "--name-only", f"{was}..{theirs}"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            continue                    # silent-ok: a repo we cannot read is not a finding
        touched = {p.strip() for p in r.stdout.splitlines() if p.strip()}
        for sub in sorted(mine & touched):
            out.append(Moved(other, sub, repo, was, theirs))
    return out


def held_by(work_chain: Chain, sid: str) -> list[str]:
    """Every subsystem this session currently holds — latest-event-wins, **no liveness filter**."""
    latest: dict[str, bool] = {}
    for e in work_chain.events():
        if e.kind == "work-claim":
            parts = e.content_hash.split(_SEP)
            if len(parts) == 3 and parts[0] == sid:
                latest[e.page] = True
        elif e.kind == "work-release" and e.content_hash == sid:
            latest[e.page] = False
    return sorted(k for k, v in latest.items() if v)


def normalize_subsystem(s: str) -> str:
    r"""Canonical key for a claimed subsystem, so equivalent spellings COLLIDE instead of silently missing
    each other (the `exact-key-grouping-is-fragile` trap — a false-negative is the worst failure for a
    collision detector): strip, `\`→`/`, drop leading `./`, collapse `//`, drop a trailing `/`.
    `./engram/store.py/` and `engram/store.py` become one key.
    """
    s = s.strip().replace("\\", "/")
    parts = [p for p in s.split("/") if p not in ("", ".")]
    return "/".join(parts)


def _overlaps(a: str, b: str) -> bool:
    """Two normalized subsystems CONTEND if equal OR one is a path-ANCESTOR of the other (a directory
    contains a file under it). Siblings (`engram/store.py` vs `engram/cli.py`) do NOT overlap.
    """
    if a == b:
        return True
    pa, pb = a.split("/"), b.split("/")
    short, long = (pa, pb) if len(pa) <= len(pb) else (pb, pa)
    return short == long[:len(short)]


def shared_checkouts(work_chain: Chain, claims: list[WorkClaim]) -> dict[str, str]:
    """`{session: repo}` for live sessions whose GIT-sourced claims come from a checkout another live
    session also claims from. In such a checkout `git status` reports every session's changes, so a git
    claim there cannot be attributed to one session — it is shown once, and it is not contention among
    them. Repo = each session's last recorded head (`record_head`).
    """
    heads = _heads(work_chain)
    repo_of = {sid: heads[sid][-1][0] for sid in {c.session for c in claims if c.claim in GIT_LABELS} if heads.get(sid)}
    by_repo: dict[str, set[str]] = {}
    for sid, repo in repo_of.items():
        by_repo.setdefault(repo, set()).add(sid)
    return {sid: repo for sid, repo in repo_of.items() if len(by_repo[repo]) >= 2}


def contention(claims: list[WorkClaim], min_sessions: int = 2,
               shared: "dict[str, str] | None" = None) -> list[tuple[str, str, list[str]]]:
    """`(project, subsystem, [session_ids])` for every OVERLAPPING subsystem cluster held by ≥2 sessions in
    one project. Subsystems are normalized and matched by path-overlap, so `engram/store.py` contends
    with `engram/` and with `./engram/store.py/` — the false negatives an exact string match would miss.
    Project-scoped: one project's `scripts/` and another's `scripts/` never collide. The displayed
    subsystem is the shallowest (the shared root), raw for readability.
    """
    out: list[tuple[str, str, list[str]]] = []
    by_project: dict[str, list[tuple[str, str, str, str]]] = {}   # project -> [(normalized, raw, session, party)]
    shared = shared or {}
    for wc in claims:
        # git claims from one SHARED checkout are one PARTY — git cannot tell those sessions' changes apart.
        party = (f"checkout:{shared[wc.session]}" if wc.session in shared and wc.claim in GIT_LABELS
                 else wc.session)
        by_project.setdefault(wc.project, []).append(
            (normalize_subsystem(wc.subsystem), wc.subsystem, wc.session, party))
    for project in sorted(by_project):
        items = by_project[project]
        parent = list(range(len(items)))                       # union-find over overlapping claims

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if _overlaps(items[i][0], items[j][0]):
                    parent[find(i)] = find(j)
        clusters: dict[int, list[int]] = {}
        for idx in range(len(items)):
            clusters.setdefault(find(idx), []).append(idx)
        for members in clusters.values():
            sessions = sorted({items[m][2] for m in members})
            if len({items[m][3] for m in members}) >= min_sessions:   # ≥threshold DISTINCT parties in one cluster
                root = min(members, key=lambda m: (items[m][0].count("/"), items[m][0]))
                out.append((project, items[root][1], sessions))
    return sorted(out)


__all__ = ["WorkClaim", "Footprint", "encode_claim", "active_claims", "contention", "shared_checkouts",
           "normalize_subsystem", "footprint", "held_by", "claim_verb",
           "has_declared_intent", "needs_scope_nudge", "INTENT_VERBS", "claims_of",
           "HEAD_KIND", "Moved", "record_head", "moved_under", "head_of", "has_repository",
           "DONE_KIND", "WorkDone", "encode_done", "done_of",
           "CARRIED_KIND", "encode_carried", "carried_of"]


# ── engrams USED per subsystem: a NEW class of evidence ────────────────────────────────

def live_contention(root, claims: list[WorkClaim]) -> list[tuple[str, str, list[str]]]:
    """Collisions among `claims`, as EVERY reader reports them — the ONE caller of `contention` in the
    package.
    """
    if not claims:
        return []
    from engram import config
    from engram.store import Store
    shared = shared_checkouts(Chain(Store(root).chain_path("work")), claims)
    return contention(claims, config.load(root).work_contention_min_sessions, shared=shared)


CARRIED_KIND = "work-carried"


def encode_carried(sid: str, promise: str) -> str:
    return _SEP.join([sid, _words(promise)])


def carried_of(work_chain: Chain, sid: str) -> list[tuple[str, str]]:
    """`(arc name, promise)` this session has already carried. Read to stay idempotent."""
    out: list[tuple[str, str]] = []
    for e in work_chain.events():
        if e.kind != CARRIED_KIND:
            continue
        parts = str(e.content_hash or "").split(_SEP)
        if parts and parts[0] == sid:
            out.append((e.page, parts[1] if len(parts) > 1 else ""))
    return out


DONE_KIND = "work-done"

SOURCE_DECLARED = "work-done"     # rung 3 — the explicit verb, always available
SOURCE_COMMIT = "commit"          # rung 1 — a commit touching a claimed subsystem (dev corpus)
SOURCE_AUTHORED = "authored"      # rung 2 — an authored typed page, the non-dev rung

#: Every rung that can SEAL a completion. Rung 4 (the once-per-session floor) is deliberately absent:
#: it is source-independent and fires no boundary — it is the reason completion evidence for a non-dev corpus
#: could be deferred and not block, because a non-dev is never worse off than *asked once per session*.
SOURCES = (SOURCE_DECLARED, SOURCE_COMMIT, SOURCE_AUTHORED)

NOT_COMPLETION_EVIDENCE = ("arc", "superarc")


def _schema_writer_operator() -> str:
    from engram import schema as _schema           # lazy: `schema` imports `work`'s neighbours
    return _schema.WRITER_OPERATOR


@dataclass(frozen=True)
class WorkDone:
    """One completion, carrying the chain `seq` that orders it."""
    seq: int
    session: str
    subsystem: str
    note: str
    #: Which rung produced it. A row from before the ladder has no third field and is
    #: `SOURCE_DECLARED` — it WAS an explicit `work-done`, so that is a reading, not a default.
    source: str = SOURCE_DECLARED
    #: what a declared completion says was being solved, and what was ruled out on the way.
    #: Empty on every row sealed before, and on every derived (commit/authored) completion.
    problem: str = ""
    ruled_out: str = ""


def encode_done(sid: str, note: str, source: str = SOURCE_DECLARED, *, problem: str = "",
                ruled_out: str = "") -> str:
    """⚠️ Appends a THIRD field. Rows written before a completion named its source have two and read back
    as `SOURCE_DECLARED`, which is what they were — an absent field is not an unknown source here.
    """
    if source not in SOURCES:
        raise ValueError(f"unknown completion source {source!r} — declare it in SOURCES")
    parts = [sid, _words(note), source]
    if (problem or "").strip() or (ruled_out or "").strip():
        import json
        parts.append(json.dumps({"problem": _words((problem or "").strip()), "ruled_out": _words((ruled_out or "").strip())}))
    return _SEP.join(parts)


#: how old HEAD's commit may be and still be the one a just-run `git commit` made. The harness carries
#: no exit status, so a REFUSED commit looks like any other command; HEAD is then an older commit.
COMMIT_FRESH_S = 300


#: where the before-command hook leaves each Bash call's START, one small file per call, named by the call's
#: own id (`<home>/calls/<tool_use_id>`): the after-command hook reads it to know which commits that call created.
CALLS_DIR = "calls"
#: A stamp older than this belongs to a call that never finished (refused, interrupted, a host that crashed): swept.
CALL_STAMP_KEEP_S = 3600.0


def _call_stamp(call_id: str) -> "_paths.Path | None":
    """Where ONE call's start is kept — `None` for an id that is not a plain token (it becomes a file
    name).
    """
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", call_id or ""):
        return None
    return _paths.private_home() / CALLS_DIR / call_id


def stamp_call(call_id: str) -> bool:
    """The BEFORE-command hook (`cli.cmd_guard`) records when this Bash call starts. One file per call, so
    two calls of one session that run side by side never share a slot.
    """
    path = _call_stamp(call_id)
    if path is None:
        return False
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _paths.atomic_write(path, repr(time.time()), private=True)
    return True


def take_call(call_id: str) -> "float | None":
    """The AFTER-command hook (`cli.cmd_observe`) reads when its call started, and the stamp is gone: it is
    used once. `None` = no stamp (a host with no before-hook, or one that did not run) ⇒ the caller
    keeps the older rule: the command names `git commit` and the folder's `HEAD` is fresh. Stamps of
    calls that never finished are swept here, so the folder holds live calls, not history.
    """
    path = _call_stamp(call_id)
    started = None
    if path is not None:
        try:
            started = float(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            started = None                         # silent-ok: no stamp, or a torn one — the caller falls back
        path.unlink(missing_ok=True)
        now = time.time()
        try:
            for other in path.parent.iterdir():
                try:
                    if now - float(other.read_text(encoding="utf-8").strip()) > CALL_STAMP_KEEP_S:
                        other.unlink(missing_ok=True)
                except (OSError, ValueError):
                    other.unlink(missing_ok=True)  # silent-ok: an unreadable stamp can never be used — it goes
        except OSError:
            pass                                   # silent-ok: no stamp folder yet — nothing to sweep
    return started


def created_since(base: str, started: float) -> "list[tuple[str, int, str]]":
    """The commits CREATED at or after `started` that stand at a branch tip or a worktree's head of the
    repository at `base`: `[(sha, committer time, subject)]`, newest first. The repository is the
    evidence — not the words of a command, and not one folder's `HEAD`.
    """
    import subprocess
    floor = int(started)                            # a commit records whole seconds
    found: dict[str, tuple[int, str]] = {}
    r = subprocess.run(["git", "-C", base, "for-each-ref", "--sort=-committerdate",
                        "--format=%(objectname)%1f%(committerdate:unix)%1f%(contents:subject)", "refs/heads"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return []                                   # not a repository (or no git): nothing was created here
    for line in r.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        if int(parts[1]) < floor:
            break                                   # newest first: everything after this is older still
        found.setdefault(parts[0], (int(parts[1]), parts[2]))
    # A worktree on a DETACHED head has no branch tip to find: its `HEAD` is read, as every worktree's is.
    w = subprocess.run(["git", "-C", base, "worktree", "list", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    head = ""
    for line in (w.stdout.splitlines() if w.returncode == 0 else []):
        if line.startswith("HEAD "):
            head = line[5:].strip()
        elif line.strip() == "detached" and head and head not in found:
            c = subprocess.run(["git", "-C", base, "log", "-1", "--format=%ct%x1f%s", head],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            parts = c.stdout.strip().split("\x1f") if c.returncode == 0 else []
            if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) >= floor:
                found[head] = (int(parts[0]), parts[1])
    return sorted(((sha, ct, subject) for sha, (ct, subject) in found.items()), key=lambda t: (-t[1], t[0]))


def ran_commit(command: str) -> bool:
    """Did this shell command run a `git commit`? The ONE definition — `seal_commit` asks it of the command
    the hook just observed, when the call's start is not known.
    """
    return "git commit" in (command or "")


def seal_commit(root, sid: str, project: str, base: str, command: str,
                started: "float | None" = None) -> "WorkDone | None":
    """A COMPLETION IS ONE COMMIT THIS SESSION MADE. Called by `cli.cmd_observe` (`PostToolUse[Bash]`)."""
    import subprocess
    from datetime import datetime
    from engram.chain import Chain
    from engram.store import Store
    if not sid:
        return None
    chain = Chain(Store(root).chain_path("work"))

    def sealed(page: str) -> bool:                # only lines holding this sha are parsed
        return any(e.kind == DONE_KIND and e.page == page for e in chain.events(contains=page))

    if started is not None:
        newest = ""
        for sha, _committed, subject in created_since(base, started):
            page = sha[:12]
            if sealed(page):
                continue                          # this commit is already a completion — whoever sealed it
            chain.append(DONE_KIND, page, encode_done(sid, subject.strip() or "(no subject)", SOURCE_COMMIT),
                         datetime.now().isoformat())
            newest = newest or page
        if not newest:
            return None
        return next((d for d in reversed(done_of(Chain(Store(root).chain_path("work")), sid))
                     if d.subsystem == newest), None)
    if not ran_commit(command):
        return None
    r = subprocess.run(["git", "-C", base, "log", "-1", "--format=%H%x1f%ct%x1f%s"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    parts = r.stdout.strip().split("\x1f") if r.returncode == 0 else []
    if len(parts) != 3 or not parts[1].isdigit():
        return None                       # not a repo, no commit yet, or git absent — nothing landed here
    sha, committed, subject = parts
    if time.time() - int(committed) > COMMIT_FRESH_S:
        return None
    page = sha[:12]
    if sealed(page):
        return None                       # this commit is already a completion — whoever sealed it
    chain.append(DONE_KIND, page, encode_done(sid, subject.strip() or "(no subject)", SOURCE_COMMIT),
                 datetime.now().isoformat())
    return done_of(Chain(Store(root).chain_path("work")), sid)[-1]


def derive_completion(root, sid: str, project: str, since_iso: str | None = None) -> "WorkDone | None":
    """A completion from the DECLARED SOURCE LADDER, sealed and named."""
    from datetime import datetime, timedelta
    from engram.chain import Chain
    from engram.store import Store

    store = Store(root)
    work_chain = Chain(store.chain_path("work"))
    since = since_iso or (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")

    import os
    from datetime import datetime
    from pathlib import Path as _Path
    pages = _Path(root) / "pages"
    cutoff = datetime.fromisoformat(since).timestamp()
    newest, newest_at = None, cutoff
    if pages.is_dir() and sid:
        with os.scandir(pages) as it:
            for entry in it:
                if not entry.name.endswith(".md") or entry.stat().st_mtime <= newest_at:
                    continue
                head = _paths.read_head(_Path(entry.path), 600)
                if not head:
                    continue              # an unreadable page is `doctor`'s business, not this gate's
                if f"session: {sid}" not in head:
                    continue
                kind = next((ln.split(":", 1)[1].strip() for ln in head.splitlines()
                             if ln.startswith("kind:")), "")
                if kind in NOT_COMPLETION_EVIDENCE:
                    continue
                writer = next((ln.split(":", 1)[1].strip() for ln in head.splitlines()
                               if ln.startswith("writer:")), "")
                if writer != _schema_writer_operator():
                    continue
                newest, newest_at = entry.name[:-3], entry.stat().st_mtime
    if newest is not None:
        return _seal_derived(root, sid, newest, "an authored page declared a unit done",
                             SOURCE_AUTHORED)
    return None


def _seal_derived(root, sid: str, subsystem: str, note: str, source: str) -> "WorkDone | None":
    """Seal a derived completion ONCE PER PIECE OF EVIDENCE, and return it — or `None` if it is already
    accounted for.
    """
    from datetime import datetime
    from engram.chain import Chain
    from engram.store import Store
    stem = normalize_subsystem(subsystem)
    chain = Chain(Store(root).chain_path("work"))
    if any(d.subsystem == stem and d.source == source for d in done_of(chain, sid)):
        return None                       # this evidence already produced a completion
    chain.append(DONE_KIND, stem, encode_done(sid, note, source), datetime.now().isoformat())
    return done_of(Chain(Store(root).chain_path("work")), sid)[-1]


def done_of(work_chain: Chain, sid: str) -> list[WorkDone]:
    """Every completion THIS session sealed, in chain order."""
    out: list[WorkDone] = []
    # only lines holding this session's id are parsed — `arc.derive` asks four times in one save.
    for e in _lines_of(work_chain, sid):                 # from the session's first line
        if e.kind != DONE_KIND or not e.page:
            continue
        parts = str(e.content_hash or "").split(_SEP)
        if not parts or parts[0] != sid:
            continue
        extra: dict = {}
        if len(parts) > 3:
            import json
            try:
                extra = json.loads(parts[3]) or {}
            except ValueError:            # silent-ok: a malformed 4th field reads as a plain completion
                extra = {}
        out.append(WorkDone(e.seq, sid, e.page, parts[1] if len(parts) > 1 else "",
                            parts[2] if len(parts) > 2 else SOURCE_DECLARED,
                            str(extra.get("problem", "")), str(extra.get("ruled_out", ""))))
    return out


USE_KIND = "work-use"


def record_use(work_chain, session: str, page: str, subsystem: str) -> None:
    """Seal that `session` used `page` while working `subsystem`."""
    work_chain.append(USE_KIND, normalize_subsystem(subsystem), _SEP.join([session, page]))


def used_on(work_chain, subsystem: str, exclude_session: str | None = None) -> dict[str, int]:
    """`{page: n_sessions}` — engrams other sessions used on this subsystem."""
    key = normalize_subsystem(subsystem)
    sessions: dict[str, set[str]] = {}
    for e in work_chain.events():
        if e.kind != USE_KIND or e.page != key:
            continue
        parts = (e.content_hash or "").split(_SEP)
        if len(parts) != 2:
            continue
        sid, page = parts
        if exclude_session and sid == exclude_session:
            continue                      # advisory to OTHERS; a session does not advise itself
        sessions.setdefault(page, set()).add(sid)
    return {page: len(sids) for page, sids in sessions.items()}


_SEEN_CONTENTION_KEY = "contention_seen"

#: how the shared-work warning OPENS: who speaks, and about what. ONE constant, so a
#: proof that the warning is ABSENT keys on the words the product really writes (a reworded text orphans every
#: `X not in output` assertion keyed on the old one).
CONTENTION_LEAD = "engram · shared work:"
CONTENTION_OWN_WORDS_FULL = 210
CONTENTION_OWN_WORDS_SHORT = 110


def contention_notice(root, session_id: str, conts: "list[tuple[str, str, list[str]]]",
                      claims: "list[WorkClaim]") -> str:
    """What to tell THIS session about the ledger, or `""` when there is nothing new. The ledger gap."""
    mine = [c for c in (conts or []) if session_id in (c[2] or [])]
    if not mine:
        return ""
    from engram.sync import internal_store as _internal
    try:
        seen = set((_internal.read(root, _SEEN_CONTENTION_KEY) or {}).get(session_id, []))
    except Exception:                      # silent-ok: an unreadable memo means we simply re-announce
        seen = set()
    fresh = [c for c in mine if f"{c[0]}::{c[1]}" not in seen]
    if not fresh:
        return ""
    try:
        # under the lock, and re-reading the session's own set INSIDE it. The outer
        # `seen` above was read before any lock, so using it here would write back a view that may
        # already be stale — the lost-update defect one layer up from the one being fixed.
        def _apply(rec: dict) -> dict:
            prev = set(rec.get(session_id) or [])
            rec[session_id] = sorted(prev | {f"{c[0]}::{c[1]}" for c in mine})
            return rec

        _internal.update(root, _SEEN_CONTENTION_KEY, _apply)
    except Exception as exc:               # a memo that cannot be written must not swallow the notice
        from engram import logs as _logs
        _logs.swallowed("work", "remembering an announced contention", exc, advisory=True)
    # the session's FIRST warning says what to do; a later one says only what is new. "First" is the
    # memo this function already keeps (nothing announced to this session yet), so the two forms need no state of
    # their own.
    full = not seen
    return _contention_text(session_id, fresh, claims, full)


def _claim_said(claims: "list[WorkClaim]", session: str, project: str, key: str) -> str:
    """What `session` says it is doing on `key` — its claim text, whole. A DECLARED claim (`editing: …`) is
    the answer when it has one, because that is the half only the session knows; otherwise how the
    ledger came to hold it (`SOURCE_LABEL`). `""` when the claims handed over hold none for it.
    """
    texts = [" ".join(wc.claim.split()) for wc in claims
             if wc.session == session and wc.project == project
             and _overlaps(normalize_subsystem(wc.subsystem), key)]
    declared = [t for t in texts if t not in SOURCE_LABEL.values()]
    return " / ".join(dict.fromkeys(declared or texts))


def _contention_text(session_id: str, fresh: "list[tuple[str, str, list[str]]]", claims: "list[WorkClaim]",
                     full: bool) -> str:
    """The shared-work warning's words — lean, and never cut."""
    groups: dict[tuple, list[str]] = {}                 # one line → its paths, in the order they were found
    others: set[str] = set()
    for project, subsystem, sessions in fresh:
        key = normalize_subsystem(subsystem)
        said: dict[str, list[str]] = {}                 # a claim's words → the sessions holding the path under them
        for other in sessions:
            if other != session_id:
                others.add(other)
                said.setdefault(_claim_said(claims, other, project, key), []).append(other[:8])
        who = " + ".join(f"session {', '.join(ids)}" + (f" · {text}" if text else "") for text, ids in said.items())
        group = (project, who)
        groups.setdefault(group, []).append(subsystem)
    n = len(fresh)
    what = (f"{n} {'' if full else 'more '}path{'' if n == 1 else 's'} you hold {'is' if n == 1 else 'are'} also held "
            f"by {'another live session' if len(others) == 1 else f'{len(others)} other live sessions'}")
    do = " — re-read before editing, commit only your own changes; claim each path you edit: engram_work_claim." if full else "."
    lines = [f"{CONTENTION_LEAD} {what}{do}"]
    for group, paths in groups.items():
        lines.append(f"  {group[1]} · [{group[0]}] {', '.join(paths)}")
    return "\n".join(lines)
