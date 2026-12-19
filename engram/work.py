"""The shared work ledger — active per-session claims + contention across parallel sessions."""
from __future__ import annotations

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


def encode_claim(sid: str, project: str, claim: str) -> str:
    return _SEP.join([sid, project, claim])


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
    """Every live claim. open_sessions = {session_id: project} for sessions with no close."""
    latest = work_chain.fold(work_chain.fold_checkpoint("work-active-claims"), _CLAIMS_FOLD, dict, _claims_step)
    owners = owner_of or {}
    live: dict[tuple[str, str], WorkClaim] = {}
    for key, (project, claim) in latest.items():
        subsystem, _, sid = key.rpartition(_SEP)
        wc = WorkClaim(sid, project, subsystem, claim)
        owner = owners.get(wc.session, wc.session)
        if owner in open_sessions:
            live[(wc.subsystem, owner)] = WorkClaim(owner, wc.project, wc.subsystem, wc.claim)
    return list(live.values())


def claims_of(work_chain: Chain, sid: str) -> list[WorkClaim]:
    """Every work-claim THIS session made — raw events, oldest first, not latest-wins."""
    out: list[WorkClaim] = []
    # only lines holding this session's id are parsed (1.4 s → a filter over the bytes on the live chain).
    for e in work_chain.events(contains=sid):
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
#: wording is unchanged from on purpose: 1,651 historical claims carry it, and re-wording it
#: would make old and new rows look like different things when they are not.
SOURCE_LABEL = {"git": "auto (git status)", "tool-calls": "auto (tool call)",
                "tool-edit": "auto (tool edit)"}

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


def _heads(work_chain: Chain) -> dict[str, list[tuple[str, str]]]:
    """`{sid: [(repo, sha), …]}` in order — every head this chain has recorded, per session."""
    out: dict[str, list[tuple[str, str]]] = {}
    for e in work_chain.events():
        if e.kind != HEAD_KIND:
            continue
        parts = (e.content_hash or "").split(_SEP)
        if len(parts) != 3:
            continue
        sid, repo, sha = parts
        out.setdefault(sid, []).append((repo, sha))
    return out


def record_head(work_chain: Chain, sid: str, project: str, repo: str, sha: str, at: str = "") -> bool:
    """Seal this session's repo head — **only when it CHANGED**. Returns whether anything was written."""
    if not (sid and repo and sha):
        return False
    prior = _heads(work_chain).get(sid) or []
    if prior and prior[-1] == (repo, sha):
        return False
    work_chain.append(HEAD_KIND, project, _SEP.join([sid, repo, sha]), at)
    return True


def head_of(work_chain: Chain, sid: str) -> str:
    """The last repo head this session recorded, or `""` if it has never recorded one."""
    entries = _heads(work_chain).get(sid) or []
    return entries[-1][1] if entries else ""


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
    'Canonical key for a claimed subsystem, so equivalent spellings COLLIDE instead of silently missing\neach other (the `exact-key-grouping-is-fragile` trap — a false-negative is the worst failure for a\ncollision detector): strip, `\\`→`/`, drop leading `./`, collapse `//`, drop a trailing `/`.\n`./engram/store.py/` and `engram/store.py` become one key.'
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
    git_label = SOURCE_LABEL["git"]
    heads = _heads(work_chain)
    repo_of = {sid: heads[sid][-1][0] for sid in {c.session for c in claims if c.claim == git_label} if heads.get(sid)}
    by_repo: dict[str, set[str]] = {}
    for sid, repo in repo_of.items():
        by_repo.setdefault(repo, set()).add(sid)
    return {sid: repo for sid, repo in repo_of.items() if len(by_repo[repo]) >= 2}


def contention(claims: list[WorkClaim], min_sessions: int = 2,
               shared: "dict[str, str] | None" = None) -> list[tuple[str, str, list[str]]]:
    """`(project, subsystem, [session_ids])` for every OVERLAPPING subsystem cluster held by ≥2 sessions in
    one project. Subsystems are normalized and matched by path-overlap ( refinement #2), so
    `engram/store.py` contends with `engram/` and with `./engram/store.py/` — the false negatives an
    exact string match would miss. Project-scoped: one project's `scripts/` and another's `scripts/`
    never collide. The displayed subsystem is the shallowest (the shared root), raw for readability.
    """
    out: list[tuple[str, str, list[str]]] = []
    by_project: dict[str, list[tuple[str, str, str, str]]] = {}   # project -> [(normalized, raw, session, party)]
    shared = shared or {}
    for wc in claims:
        # git claims from one SHARED checkout are one PARTY — git cannot tell those sessions' changes apart.
        party = (f"checkout:{shared[wc.session]}" if wc.session in shared and wc.claim == SOURCE_LABEL["git"]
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
           "HEAD_KIND", "Moved", "record_head", "moved_under", "head_of",
           "DONE_KIND", "WorkDone", "encode_done", "done_of",
           "CARRIED_KIND", "encode_carried", "carried_of"]


# ── engrams USED per subsystem: a NEW class of evidence ────────────────────────────────

CARRIED_KIND = "work-carried"


def encode_carried(sid: str, promise: str) -> str:
    return _SEP.join([sid, promise])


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
#: it is source-independent and fires no boundary — it is the reason is a deferral and
#: not a blocker, because a non-dev is never worse off than *asked once per session*.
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
    """⚠️ Appends a THIRD field. Rows written before have two and read back as `SOURCE_DECLARED`, which is
    what they were — an absent field is not an unknown source here.
    """
    if source not in SOURCES:
        raise ValueError(f"unknown completion source {source!r} — declare it in SOURCES")
    parts = [sid, note, source]
    if (problem or "").strip() or (ruled_out or "").strip():
        import json
        parts.append(json.dumps({"problem": (problem or "").strip(), "ruled_out": (ruled_out or "").strip()}))
    return _SEP.join(parts)


def _committed_subsystems(base: str, since_iso: str) -> set[str]:
    """Paths touched by commits in `base` since `since_iso` — the COMMIT BOUNDARY, not git's presence."""
    import subprocess
    r = subprocess.run(["git", "-C", base, "log", "--since", since_iso, "--name-only",
                        "--pretty=format:"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return set()                      # not a repo, or git absent — the ladder falls through
    return {ln.strip() for ln in r.stdout.splitlines() if ln.strip()}


#: how old HEAD's commit may be and still be the one a just-run `git commit` made. The harness carries
#: no exit status, so a REFUSED commit looks like any other command; HEAD is then an older commit.
COMMIT_FRESH_S = 300


def ran_commit(command: str) -> bool:
    """Did this shell command run a `git commit`? The ONE definition — `arc._commits_of_session` asks it of
    the trace, `seal_commit` of the command the hook just observed.
    """
    return "git commit" in (command or "")


def seal_commit(root, sid: str, project: str, base: str, command: str) -> "WorkDone | None":
    """a COMPLETION IS ONE COMMIT THIS SESSION MADE. Called by `cli.cmd_observe` (`PostToolUse[Bash]`)."""
    import subprocess
    import time
    from datetime import datetime
    from engram.chain import Chain
    from engram.store import Store
    if not sid or not ran_commit(command):
        return None
    r = subprocess.run(["git", "-C", base, "log", "-1", "--format=%H%x1f%ct%x1f%s"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    parts = r.stdout.strip().split("\x1f") if r.returncode == 0 else []
    if len(parts) != 3 or not parts[1].isdigit():
        return None                       # not a repo, no commit yet, or git absent — nothing landed here
    sha, committed, subject = parts
    if time.time() - int(committed) > COMMIT_FRESH_S:
        return None
    page = sha[:12]
    chain = Chain(Store(root).chain_path("work"))
    if any(e.kind == DONE_KIND and e.page == page for e in chain.events()):
        return None                       # this commit is already a completion — whoever sealed it
    chain.append(DONE_KIND, page, encode_done(sid, subject.strip() or "(no subject)", SOURCE_COMMIT),
                 datetime.now().isoformat())
    return done_of(Chain(Store(root).chain_path("work")), sid)[-1]


def derive_completion(root, sid: str, project: str, base: str | None = None,
                      since_iso: str | None = None) -> "WorkDone | None":
    """A completion from the DECLARED SOURCE LADDER, sealed and named ( rungs 1–2)."""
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
    for e in work_chain.events(contains=sid):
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


def contention_notice(root, session_id: str, conts: "list[tuple[str, str, list[str]]]") -> str:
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
    lines = ["🚨 SHARED WORK LEDGER — another live session is on what you are touching:"]
    for project, subsystem, sessions in fresh:
        others = ", ".join(s[:8] for s in sessions if s != session_id)
        lines.append(f"   [{project}] {subsystem} — also held by {others}")
    lines.append("   Claim before you touch it, and claim the PATH, not just the subsystem:")
    lines.append("   engram work-claim --subsystem <path> --claim 'editing: <why>'")
    return "\n".join(lines)
