"""`thread` — the CROSS-SESSION unit."""
from __future__ import annotations

import re
import time
from pathlib import Path

from engram import paths as _paths
from engram import schema as _schema
from engram.frames import _CONCRETE, concrete
from engram import pending as _pending

SETTINGS: tuple[tuple[str, int, str], ...] = (
    ("later_arcs", 5,
     "When a frame's session has an ARC: how many LATER arcs whose did/also best match this arc's next/also "
     "become candidates. Measured: the true continuation ranked at worst 4th."),
    ("arc_match_min_tokens", 2,
     "When a frame's session has NO arc: how many distinctive words its problem must share with an arc's "
     "next/also for that arc's session to become a candidate."),
    ("frames_per_group", 7,
     "The most frames shown to the judge from any one session. A bigger session keeps the frames that share "
     "words with the open frame first, then those closest in meaning. Measured on real threads: 60 of 67 members kept "
     "at 7 against 61 at 10, at 19% fewer tokens per call."),
    ("cut_min_shared_words", 2,
     "How many distinctive words a frame must share with an open frame to be kept first when a session "
     "has more frames than frames_per_group."),
    ("batch_size", 4,
     "The most open frames judged together in ONE model call (they share candidates)."),
    ("sweep_token_budget", 50000,
     "The most tokens one thread sweep may spend; the sweep stops before a call would exceed it."),
)


def settings(root) -> dict[str, int]:
    """The `[threads]` section of `<root>/config.toml`, validated — via `config.section_values`."""
    from engram import config as _config
    return _config.section_values(root, "threads", SETTINGS)


def config_block(values: dict | None = None) -> str:
    """The commented `[threads]` section, via the ONE renderer `config.section_block`."""
    from engram import config as _config
    return _config.section_block("threads", [
        "How cross-session THREADS are assembled from session frames. Read by engram's",
        "thread sweep; an unknown key here is warned about, a non-integer value refused."], SETTINGS, values)


ARC_STOP = frozenset(
    "that this with from were when then than into does have been which what they them there their about "
    "would could should after before while still only also just more most some such your will need needs "
    "session user assistant".split())


def _arc_tokens(text: str) -> set[str]:
    from engram.grounding import WORD
    return set(WORD.findall((text or "").lower())) - ARC_STOP


def _arcs(root, project: str, starts: dict[str, str]) -> list[dict]:
    """Every arc of `project`: name, session, start, `next`+`also`, `did`+`also`, `closes`. ONE pass."""
    out = []
    for page in (Path(root) / "pages").glob("arc-*.md"):
        text = page.read_text(encoding="utf-8", errors="replace")
        head = text.split("\n---", 1)[0]
        sess = re.search(r"^session:\s*(\S+)\s*$", head, re.M)
        proj = re.search(r"^projects:\s*\[([^\]]*)\]", head, re.M)
        if not sess or not proj or project not in [x.strip() for x in proj.group(1).split(",")]:
            continue
        slots = _schema.parse_slots("arc", text)
        started = re.search(r"^started:\s*(\S+)\s*$", head, re.M)
        out.append({"name": page.stem, "session": sess.group(1),
                    "start": starts.get(sess.group(1)) or (started.group(1) if started else ""),
                    "next_also": f"{slots.get('next', '')} {slots.get('also', '')}",
                    "did_also": f"{slots.get('did', '')} {slots.get('also', '')}",
                    "closes": slots.get("closes", "") or ""})
    return out


#: a finding id as a frame names it.
FINDING_ID = re.compile(r"\b[A-Z][A-Z0-9]{0,5}(?:-[A-Z][A-Z0-9]*)*-\d+\b")   # prefixes kept, single letters counted


def id_index(root, project: str) -> dict[str, set[str]]:
    """`{finding id: sessions whose frames name it}`, for ONE project. One pass over frame heads."""
    out: dict[str, set[str]] = {}
    for page in (Path(root) / "pages").glob("frame-*.md"):
        head = _paths.read_frame_head(page)
        if project not in _projects_of(head):
            continue
        text = f"{_problem_of(head)} {_outcome_of(head)} {' '.join(_ruled_out_of(head))}"
        for fid in set(FINDING_ID.findall(text)):
            out.setdefault(fid, set()).add(_session_of(head))
    return out


def candidate_sessions(root, open_frame: dict, project: str, *, cfg: dict | None = None,
                       starts: dict[str, str] | None = None, arcs: list[dict] | None = None,
                       ids: dict[str, set[str]] | None = None) -> tuple[set[str], str]:
    """The sessions whose frames may continue this open frame. Deterministic, no model."""
    from engram import session as _session
    cfg = cfg or settings(root)
    starts = _session.started_at_all(root) if starts is None else starts
    arcs = _arcs(root, project, starts) if arcs is None else arcs
    own = open_frame.get("session", "")
    out = {own}
    # sessions whose frames name a finding id this open frame names, on EITHER path. The path
    # label stays the arc path's: an id only ever ADDS sessions to it.
    for fid in FINDING_ID.findall(f"{open_frame.get('problem', '')} {open_frame.get('outcome', '')}"):
        out |= (ids or {}).get(fid, set())
    mine = next((a for a in arcs if a["session"] == own), None)
    if mine is None:
        want = _arc_tokens(open_frame.get("problem", ""))
        out |= {a["session"] for a in arcs
                if len(want & _arc_tokens(a["next_also"])) >= cfg["arc_match_min_tokens"]}
        return out, "no-arc"
    out |= {a["session"] for a in arcs if mine["name"] in a["closes"]}
    promise = _arc_tokens(mine["next_also"])
    later = [a for a in arcs if a["session"] != own and a["start"] and mine["start"] and a["start"] > mine["start"]]
    ranked = sorted(((len(promise & _arc_tokens(a["did_also"])), a["start"], a["session"]) for a in later),
                    key=lambda r: (-r[0], r[1]))
    out |= {sid for shared, _start, sid in ranked[:cfg["later_arcs"]] if shared >= 1}
    return out, "arc"


MAX_WAYPOINTS = 12

_WEAK = frozenset({"the", "and", "for", "was", "not", "this", "that", "with", "from"})


def _tokens(text: str) -> set[str]:
    return {t.strip("`").lower() for t in _CONCRETE.findall(text or "")
            if len(t.strip("`")) > 2 and t.strip("`").lower() not in _WEAK}


def join_evidence(problem_a: str, problem_b: str) -> list[str]:
    """Concrete tokens two problems share — EVIDENCE for a join, never a gate on one."""
    return sorted(_tokens(problem_a) & _tokens(problem_b))


_REFUSALS = frozenset({"none", "n/a", "na", "nothing", "unknown", "-", "—", "tbd"})


def _is_content(value) -> bool:
    return bool(str(value or "").strip()) and str(value).strip().lower().rstrip(".") not in _REFUSALS


#: Words too common to ground a waypoint in a recorded dead end.
_GROUND_STOP = frozenset({"ruled", "tried", "that", "this", "with", "from", "were", "was", "because",
                          "when", "then", "than", "into", "does", "have", "been", "which"})


def _ruled_out_of(head: str) -> list[str]:
    """A frame's `ruled_out:` metadata, `;;`-separated. `[]` when it recorded none."""
    m = re.search(r"^ruled_out:\s*(.*)$", head.split("\n---", 1)[0], re.M)
    return [x.strip() for x in m.group(1).split(";;") if x.strip()] if m else []


def veto(proposal: dict, members: list[dict], joined_from: str = "") -> list[str]:
    """Reasons to REFUSE this thread's closure. `[]` means *nothing refused it* — never *approved*."""
    reasons: list[str] = []
    # an OPEN thread claims no closure, so rule 1 and rule 2's empty-path refusal do not apply to
    # it (an open thread may have ruled nothing out yet). Everything else still binds.
    closed = proposal.get("status", "closed") != "open"

    # 1 · a member that never closed, and nothing in this thread supersedes it
    superseded = {n for m in members for n in (m.get("supersedes") or [])}
    for m in members if closed else []:
        outcome = (m.get("outcome") or "").strip().lower()
        if outcome.startswith("unresolved:") and m.get("name") not in superseded:
            reasons.append(f"member {m.get('name')!r} is still unresolved and nothing supersedes it")

    # 2 · every slot is required — a half-filled thread is unusable, and `path` is the whole point
    problem = (proposal.get("problem") or "").strip()
    resolution = (proposal.get("resolution") or "").strip()
    path = [w for w in (proposal.get("path") or []) if _is_content(w)]
    if not _is_content(problem):
        reasons.append("`problem` is empty")
    if not _is_content(resolution):
        reasons.append("`resolution` is empty — say what closed it, or `abandoned: <why>`")
    if not path and closed:
        reasons.append("`path` is empty or a refusal token — what was tried and ruled out is why a "
                       "thread beats a frame, and a thread that ruled nothing out is a frame")

    # 3 · the problem is the LEDE and the only text a search matches on
    if problem and not concrete(problem):
        reasons.append("`problem` names nothing concrete — it would be unfindable")

    recorded = [w for m in members for w in (m.get("ruled_out") or [])]
    if path and recorded:
        from engram.grounding import WORD
        words = lambda t: set(WORD.findall(t.lower())) - _GROUND_STOP
        if not any(len(words(w) & words(r)) >= 2 for w in path for r in recorded):
            reasons.append("`path` is grounded in no member's `ruled_out` — a dead end nobody recorded "
                           "is invented, and an invented dead end sends the next reader the wrong way")

    # 4 · a path this long is a LOG. Bounded by WAYPOINTS, never characters — a byte cap would
    #     truncate a genuine thread into something that looks complete.
    if len(path) > MAX_WAYPOINTS:
        reasons.append(f"`path` has {len(path)} waypoints (max {MAX_WAYPOINTS}) — that is a log, "
                       f"not a distillation; nothing is truncated, the proposal is refused")
    return reasons


#: ASSEMBLE. Given ONE open thread and candidate frames from OTHER sessions, decide whether
#: any of them continue it and — only if it genuinely closed — assemble the thread.
ASSEMBLE = """You are deciding whether a piece of unfinished work was ever FINISHED — later in its OWN session, or in a later session.

A candidate from the SAME session as an open thread, LATER in it, that finished the same problem CLOSES that thread exactly as a later session would: answer it with MEMBERS naming that candidate and the RESOLUTION it reached. The hard rules below still hold — a shared word or file is never enough.

Below are one or more OPEN THREADS (O1, O2, …): problems someone hit and did not resolve. Under them are
CANDIDATE pieces of work, grouped by the SESSION they came from, oldest session first — chosen because
those sessions follow the open threads' own session or took up what it promised. Some may be from the
same session as an open thread; those are siblings and count exactly like any other candidate.

Most candidates will be unrelated. Saying so is the expected answer.

A thread may span several sessions OR live inside ONE long session. Either way it joins at least TWO
pieces of work on the same problem. Take every candidate that genuinely belongs, from as many sessions as
apply. The open threads above may belong together too — name another open thread's id in MEMBERS when it is
the same problem.

A thread may still be OPEN: genuinely linked pieces of work on one problem that has not been finished yet
are a thread too, and saying so is useful — write it with RESOLUTION "open: <what is still missing>".

Answer EVERY open thread, one block each, the block starting with its label alone on a line (`O1:`).
Each block is EXACTLY one of these two shapes.

If NO candidate continues that thread, the block is:
O1:
NONE

If one or more DO continue it, the block is:
O1:

MEMBERS: <candidate ids that are the same thread, comma-separated>
PROBLEM: <one sentence — what the thread was about. MUST name something concrete:
          a path, an identifier, a symbol, an error, a command or a number>
RESOLUTION: <what finally closed it — or "abandoned: <why>" if the work was dropped,
             superseded or deliberately deferred forever — or "open: <what is still missing>"
             if the linked work has not finished yet>
PATH: <one line per waypoint — what was TRIED AND RULED OUT along the way, drawn from
       the "Ruled out:" lines above. NEVER invent a dead end nobody recorded.
       This is the most valuable part: someone hitting this later needs to know
       which roads are dead, not just where the road ended. An OPEN thread may
       write NONE here if nothing has been ruled out yet; a closed one may not.>

HARD RULES
- A candidate is the SAME THREAD only if it is about the same underlying problem. Two pieces of work
  that merely touch the same file, or use the same word, are NOT the same thread.
- NEVER invent a resolution. If the work is linked but still unfinished in every candidate, write it as
  OPEN ("open: <what is still missing>") — never as closed. If nothing genuinely continues it, NONE.
- "abandoned: <why>" is a FIRST-CLASS ending. Work that was dropped or superseded genuinely closed;
  forcing it to look resolved is worse than leaving it open.
- PATH is what was ruled OUT, not a summary of what happened. A CLOSED thread with
  nothing ruled out is just a frame — output NONE for it.

Output ONLY that. No preamble, no commentary.

--- OPEN THREADS ---
{threads}
--- CANDIDATES (grouped by session, oldest first) ---
{candidates}
--- END ---"""


#: what may wrap a member id the judge writes back: the `[name]` it is SHOWN in
#: (`_render_candidates`), a `[a, b]` list, and code or quote marks.
_MEMBER_WRAP = " \t[]`'\""


def _member_name(token: str) -> str:
    """One `MEMBERS` item as a bare id — the ONE normaliser between the shape a candidate is shown in and
    the shape it is matched in. It strips the ENDS only: a name that is not a candidate after this is
    still refused by `_close`, never trimmed.
    """
    return str(token).strip(_MEMBER_WRAP)


def parse_assembly(raw: str) -> dict | None:
    """`MEMBERS/PROBLEM/RESOLUTION/PATH` → a proposal, or `None` for the NONE escape."""
    text = (raw or "").strip()
    if not text or text.upper().startswith("NONE"):
        return None
    out: dict = {"members": [], "problem": "", "resolution": "", "path": []}
    key = None
    for line in text.splitlines():
        s = re.sub(r"^\s*[-*]\s*", "", line).replace("**", "").strip()
        low = s.upper()
        if low.startswith("MEMBERS:"):
            out["members"] = [n for n in (_member_name(m) for m in s[8:].split(",")) if n]
            key = None
        elif low.startswith("PROBLEM:"):
            out["problem"] = s[8:].strip()
            key = None
        elif low.startswith("RESOLUTION:"):
            out["resolution"] = s[11:].strip()
            key = None
        elif low.startswith("PATH:"):
            rest = s[5:].strip()
            key = "path"
            if rest:
                out["path"].append(rest)
        elif key == "path" and s:
            out["path"].append(s)
    # a third shape: linked but unfinished. `NONE` in PATH is a refusal token, never a waypoint.
    out["status"] = "open" if out["resolution"].lower().startswith("open:") else "closed"
    out["path"] = [w for w in out["path"] if w.strip().upper() != "NONE"]
    return out if (out["problem"] or out["resolution"] or out["path"]) else None


def _engram_sources(root) -> dict[str, set[str]]:
    """engram → the frames it was distilled from (`source:` + `also_from:`), in ONE pass."""
    out: dict[str, set[str]] = {}
    for p in (Path(root) / "pages").glob("*.md"):
        if p.name.startswith(("frame-", "discussion-", "thread-", "arc-", "superarc")):
            continue
        head = _paths.read_frontmatter(p).split("\n---", 1)[0]
        got = set(re.findall(r"^source:\s*(frame-\S+)\s*$", head, re.M))
        m = re.search(r"^also_from:\s*\[(.*)\]", head, re.M)
        if m:
            got |= {x.strip() for x in m.group(1).split(",") if x.strip()}
        if got:
            out[p.stem] = got
    return out


def context_index(root) -> dict:
    """`{"sources": engram→frames, "peers": engram→engrams answering a shared ask}` — built ONCE per sweep."""
    from engram.store import Store
    by_ask: dict[str, set[str]] = {}
    for eng, asks in Store(root)._contexts_by_engram().items():
        for a in asks:
            by_ask.setdefault(a, set()).add(eng)
    peers: dict[str, set[str]] = {}
    for engs in by_ask.values():
        for e in engs:
            peers.setdefault(e, set()).update(engs - {e})
    return {"sources": _engram_sources(root), "peers": peers}


def _rung_context(root, frame: str, index: dict | None = None) -> list[str]:
    """Rung 1 — frames whose engrams answer the SAME ask as this frame's engrams. Evidence."""
    idx = index if index is not None else context_index(root)
    src = idx["sources"]
    mine = {e for e, fs in src.items() if frame in fs}
    out: list[str] = []
    for e in sorted({p for m in mine for p in idx["peers"].get(m, set())} - mine):
        out += sorted(src.get(e, ()))
    return out


def thread_name(problem: str, members: list[str]) -> str:
    """IDENTITY IS A CONTENT HASH, like a frame's — a thread is immutable once closed."""
    import hashlib

    from engram import naming
    digest = hashlib.sha256(f"{problem}|{sorted(members)}".encode()).hexdigest()[:8]
    return naming.page_name("thread", problem, suffix=digest, fallback="thread")


def write_thread(root, project: str, proposal: dict, members: list[dict],
                 evidence: list[str]) -> "Path":
    """Write the thread page. **SELF-CONTAINED — that is a requirement, not a preference.**"""
    from engram.store import Store

    store = Store(root)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    names = [m.get("name", "") for m in members]
    name = thread_name(proposal["problem"], names)
    sessions = sorted({m.get("session", "") for m in members if m.get("session")})
    # an OPEN thread may have ruled nothing out yet; it says so rather than leaving a blank slot.
    path_lines = "\n".join(f"- {w}" for w in proposal["path"]) or "- nothing ruled out yet — the thread is open"

    page = store.pages_dir / f"{name}.md"
    _pending.write_page(page,
        f"---\nname: {name}\nkind: thread\nprojects: [{project}]\n"
        f"members: {names}\nsessions: {sessions}\nstatus: {proposal.get('status', 'closed')}\n"
        f"join_evidence: {evidence}\n---\n"
        f"**Problem:** {proposal['problem']}\n\n"
        f"**Resolution:** {proposal['resolution']}\n\n"
        f"{_schema.slot_label('path')}\n{path_lines}\n\n"
        # Provenance, not content: the thread must still read correctly when every page named here
        # has been pruned. `sessions:` is what a reader follows if the sources DO still exist.
        f"*Assembled across {len(sessions)} session(s) from {len(names)} frame(s). "
        f"Self-contained: this page does not depend on those pages surviving.*\n", credentials=_pending.WRITER)
    return page


#: Every way `assemble` can end. `None` alone could not say WHICH, so 757 `assemble` calls
#: left no record of why 10 threads were all that ever formed. `UNAVAILABLE` is the one exit that is
#: not an answer about the frame: no model, or an endpoint that refused.
EXITS = ("unavailable", "no_candidates", "model_none", "single_member", "veto",
         "written")


#: where a VETO's reasons live on the frame, and how long they may be. A sibling of `judged:`,
#: never part of it: `_judged`'s reader accepts a signature, a time and ONE word, so reason text on that line would
#: make the frame read as never judged and every sweep would re-ask it.
JUDGED_WHY_KEY = "judged_why"
JUDGED_WHY_MAX = 400


def _why_line(reasons: list) -> str:
    """A veto's reasons as ONE bounded line: verbatim, joined by ` | `, a cut marked with `…`."""
    line = " | ".join(" ".join(str(r).split()) for r in reasons if str(r).strip())
    return line if len(line) <= JUDGED_WHY_MAX else line[:JUDGED_WHY_MAX - 1].rstrip() + "…"


def _exit(stats: dict | None, why: str, **extra) -> None:
    if stats is not None:
        stats["exit"] = why
        stats.update(extra)


_BATCH_REPLY_TOKENS = 250


def _position(head: str) -> int:
    """A frame's place in its session — the first turn of its `ranges:`; frames with none sort last."""
    m = re.search(r"^ranges:\s*\[\((\d+)", head, re.M)
    return int(m.group(1)) if m else 10 ** 9


def candidate_frames(root, sessions: set[str], open_frames: list[dict], *, cfg: dict | None = None,
                     starts: dict[str, str] | None = None, stats: dict | None = None) -> list:
    """The frames of the candidate SESSIONS, grouped by session, oldest session first."""
    from engram import session as _session
    cfg = cfg or settings(root)
    starts = _session.started_at_all(root) if starts is None else starts
    by_sess: dict[str, list[tuple[int, str, str]]] = {}
    for page in (Path(root) / "pages").glob("frame-*.md"):
        head = _paths.read_frame_head(page)
        sid = _session_of(head)
        if sid in sessions and head:
            by_sess.setdefault(sid, []).append((_position(head), page.stem, head))
    own = {o.get("session", "") for o in open_frames}
    first_open = {o.get("session", ""): min((_position(_paths.read_frame_head(
        Path(root) / "pages" / f"{x['name']}.md")) for x in open_frames
        if x.get("session") == o.get("session")), default=0) for o in open_frames}
    out: list = []
    for sid in sorted(by_sess, key=lambda x: (starts.get(x) or "9999", x)):
        group = sorted(by_sess[sid])
        if sid in own:
            group = [g for g in group if g[0] >= first_open.get(sid, 0)] or group
        if len(group) > cfg["frames_per_group"]:
            if stats is not None:
                stats["cut"] = stats.get("cut", 0) + len(group) - cfg["frames_per_group"]
            group = _keep(root, group, open_frames, cfg, stats)
        out += [(name, head) for _p, name, head in group]
    return out


def _slots_text(head: str) -> str:
    """What a frame IS for the cut: problem + outcome + ruled out — the judge's own view of it."""
    return f"{_problem_of(head)} {_outcome_of(head)} {' '.join(_ruled_out_of(head))}"


#: How long the cut waits for the daemon's meaning scores. A cold vector is ~0.26 s, so a 40-frame group is
#: ~10 s the first time and ~0 after (the daemon caches by text). Past this the cut is lexical, and SAYS so.
SIMILAR_TIMEOUT_S = 30.0


def _keep(root, group: list, open_frames: list[dict], cfg: dict, stats: dict | None) -> list:
    """The `frames_per_group` frames of one session most likely to CONTINUE the open frames."""
    queries = []
    for o in open_frames:
        head = _paths.read_frame_head(Path(root) / "pages" / f"{o.get('name', '')}.md")
        queries.append(_slots_text(head) if head else f"{o.get('problem', '')} {o.get('outcome', '')}")
    want = [_arc_tokens(q) for q in queries]
    shared = {name: max((len(w & _arc_tokens(_slots_text(head))) for w in want), default=0)
              for _p, name, head in group}
    strong = sorted((g for g in group if shared[g[1]] >= cfg["cut_min_shared_words"]),
                    key=lambda g: (-shared[g[1]], g[0]))[:cfg["frames_per_group"]]
    rest = [g for g in group if g not in strong]
    room = cfg["frames_per_group"] - len(strong)
    meaning: dict[str, float] = {}
    if room and rest:
        from engram import control as _control
        reply = _control.call(root, "similar", {"queries": queries,
                                                "texts": {name: _slots_text(head) for _p, name, head in rest}},
                              timeout=SIMILAR_TIMEOUT_S)
        result = (reply or {}).get("result") or {}
        if result.get("backend") == "embed":
            meaning = {n: float(s) for n, s in (result.get("scores") or {}).items()}
        else:
            if stats is not None:
                stats["cut_lexical_only"] = stats.get("cut_lexical_only", 0) + 1
            from engram import logs as _logs
            _logs.get("threads").info("cut: meaning unavailable (%s) — lexical, then position",
                                      "no daemon" if reply is None else "daemon has no model")
    rest.sort(key=lambda g: (-meaning.get(g[1], 0.0), g[0]))
    return sorted(strong + rest[:room])


def _render_candidates(cands: list, starts: dict[str, str], exclude=frozenset()) -> str:
    """Candidates GROUPED BY SESSION, each a distilled row — never page text."""
    blocks, current = [], None
    for n, h in cands:
        if n in exclude:
            continue
        sid = _session_of(h)
        if sid != current:
            current = sid
            blocks.append(f"## session {sid[:8]} · started {starts.get(sid, 'undated')[:16]}")
        blocks.append(f"[{n}]\nProblem: {_problem_of(h)}\nOutcome: {_outcome_of(h)}"
                      + (f"\nRuled out: {' ;; '.join(_ruled_out_of(h))}" if _ruled_out_of(h) else ""))
    return "\n\n".join(blocks)


def _split_blocks(reply: str, n: int) -> dict[int, str]:
    """`O<i>:` blocks of a batched reply → `{i: block text}`. A missing block is simply absent."""
    out: dict[int, str] = {}
    parts = re.split(r"(?m)^\s*\**O(\d+)\**\s*:\s*", reply or "")
    for k in range(1, len(parts) - 1, 2):
        i = int(parts[k])
        if 1 <= i <= n and i not in out:
            out[i] = parts[k + 1].strip()
    return out


def judge_batch(root, open_frames: list[dict], project: str, cands: list, *, llm_fn=None,
                rungs: dict | None = None, starts: dict[str, str] | None = None,
                stats: list | None = None) -> list:
    """ONE model call judges every open frame of a batch against the SAME candidates."""
    from engram import llm as _llm, session as _session
    from engram.store import Store
    store = Store(root)
    stats = stats if stats is not None else [{} for _ in open_frames]
    llm_fn = llm_fn or _default_llm(root)
    if llm_fn is None:
        for st in stats:
            _exit(st, "unavailable")
        return []
    names = {n for n, _h in cands}
    if not (names - {o.get("name", "") for o in open_frames}):
        for st in stats:
            _exit(st, "no_candidates")
        return []
    starts = _session.started_at_all(root) if starts is None else starts
    threads_txt = []
    for i, o in enumerate(open_frames, 1):
        ro = _ruled_out_of(_paths.read_frame_head(store.pages_dir / f"{o.get('name', '')}.md"))
        threads_txt.append(f"O{i}: [{o.get('name', '')}] (session {o.get('session', '')[:8]})\n"
                           f"Problem: {o.get('problem', '')}\nOutcome: {o.get('outcome', '')}"
                           + (f"\nRuled out: {' ;; '.join(ro)}" if ro else ""))
    with _llm.availability_scope() as _endpoint:
        reply = llm_fn(ASSEMBLE.format(threads="\n\n".join(threads_txt),
                                       candidates=_render_candidates(
                                           cands, starts, exclude={o.get("name", "") for o in open_frames})),
                     "assemble")
    blocks = _split_blocks(reply or "", len(open_frames))
    made = []
    for i, (o, st) in enumerate(zip(open_frames, stats), 1):
        if _endpoint["unavailable"]:
            _exit(st, "unavailable")
            continue
        proposal = parse_assembly(blocks.get(i, "NONE") if len(open_frames) > 1 else (blocks.get(1) or reply or ""))
        if proposal is None:
            _exit(st, "model_none")
            continue
        page = _close(root, store, o, project, proposal, cands, dict(rungs or {}), st)
        if page is not None:
            made.append(page)
    return made


def _close(root, store, open_frame: dict, project: str, proposal: dict, cands: list, rungs: dict,
           stats: dict | None):
    """One proposal → a thread page, or `None` with the exit named. The gate may only REFUSE."""
    problem = open_frame.get("problem", "")
    allowed = {n for n, _h in cands} - {open_frame.get("name", "")}
    stray = [m for m in proposal["members"] if m not in allowed and m != open_frame.get("name", "")]
    if stray:
        _exit(stats, "veto", veto=[f"names frames that were not among its candidates: {stray}"])
        return None
    _open_ro = _ruled_out_of(_paths.read_frame_head(store.pages_dir / f"{open_frame.get('name', '')}.md"))
    chosen = [n for n, _h in cands if n in proposal["members"] and n in allowed]
    members = [{"name": n, "outcome": _outcome_of(h), "session": _session_of(h),
                "ruled_out": _ruled_out_of(h)} for n, h in cands if n in chosen]
    members.insert(0, {"name": open_frame.get("name", ""), "outcome": open_frame.get("outcome", ""),
                       "session": open_frame.get("session", ""), "ruled_out": _open_ro})
    # 🚨 THE FRAMES THAT CLOSED SUPERSEDE THE FRAMES THAT DID NOT — which is what a thread IS.
    _open_names = [m["name"] for m in members
                   if (m.get("outcome") or "").strip().lower().startswith("unresolved:")]
    for m in members:
        if not (m.get("outcome") or "").strip().lower().startswith("unresolved:"):
            m["supersedes"] = list(_open_names)
    if len(members) < 2:
        _exit(stats, "single_member")
        return None                                   # a thread of one is a frame, not a thread
    evidence = join_evidence(problem, " ".join(_problem_of(h) for n, h in cands if n in chosen))
    evidence += [f"via {rungs[n]}: {n}" for n in chosen if rungs.get(n)]
    if (_reasons := veto(proposal, members, joined_from=problem)):
        _exit(stats, "veto", veto=_reasons)
        return None                                   # refused — and the reasons are the caller's
    _exit(stats, "written")
    page = merge_into(root, project, proposal, members, evidence)
    if stats is not None:
        stats.update({"thread": page.stem, "status": proposal.get("status", "closed")})
    from engram import queue as _queue
    _queue.enqueue(_queue.FRAME_CANDIDATE,
                   {"frame": page.stem, "session": open_frame.get("session", ""), "project": project},
                   proposal["problem"])
    return page


def _closing_siblings(root, open_frames: list[dict]) -> list:
    """The frames of an open frame's OWN session that may have CLOSED it, sent past the cut."""
    want: dict[str, tuple[int, set[str]]] = {}
    for o in open_frames:
        ids = set(FINDING_ID.findall(f"{o.get('problem', '')} {o.get('outcome', '')}"))
        if not ids:
            continue
        pos = _position(_paths.read_frame_head(Path(root) / "pages" / f"{o.get('name', '')}.md"))
        sid = o.get("session", "")
        at, have = want.get(sid, (pos, set()))
        want[sid] = (min(at, pos), have | ids)
    if not want:
        return []
    out = []
    for page in sorted((Path(root) / "pages").glob("frame-*.md")):
        sib = _paths.read_frame_head(page)
        sid = _session_of(sib)
        if sid not in want:
            continue
        at, ids = want[sid]
        outcome = _outcome_of(sib)
        if (_position(sib) > at and outcome and not outcome.lower().startswith("unresolved:")
                and ids & set(FINDING_ID.findall(f"{_problem_of(sib)} {outcome}"))):
            out.append((page.stem, sib))
    return out


def group_candidates(root, open_frames: list[dict], sessions: set[str], path: str, *,
                     cfg: dict | None = None, starts: dict[str, str] | None = None,
                     stats: dict | None = None, ctx: dict | None = None) -> tuple[list, dict]:
    """The candidates ONE judge call sees for a group of open frames, and the path that offered each."""
    cands = candidate_frames(root, sessions, open_frames, cfg=cfg, starts=starts, stats=stats)
    rungs = {n: path for n, _h in cands}
    for n, head in _closing_siblings(root, open_frames):
        if n not in rungs:
            cands.append((n, head))
            rungs[n] = "sibling"
    ctx = ctx if ctx is not None else context_index(root)
    for f in open_frames:
        for n in _rung_context(root, f.get("name", ""), ctx):
            if n not in rungs:
                head = _paths.read_frame_head(Path(root) / "pages" / f"{n}.md")
                if head:
                    cands.append((n, head))
                    rungs[n] = "context"
    return cands, rungs


def _frame_slot(head: str, slot: str) -> str:
    """"""
    from engram import schema as _schema
    return (_schema.parse_slots("session-frame", head).get(slot) or "").strip()


def _problem_of(head: str) -> str:
    return _frame_slot(head, "problem")


def _outcome_of(head: str) -> str:
    return _frame_slot(head, "outcome")


def _session_of(head: str) -> str:
    for line in head.splitlines():
        if line.startswith("session: "):
            return line.split("session: ", 1)[1].strip()
    return ""


def _default_llm(root):
    from engram import config, llm
    if not config.load(root).enables("llm"):
        return None
    return lambda prompt, op: llm.complete(prompt, store_root=root, op=op)      # no default op


def _projects_of(head: str) -> set[str]:
    """The `projects:` FIELD of a page's frontmatter — never a text match."""
    from engram.arc import frontmatter_in

    raw = (frontmatter_in(head).get("projects") or "").strip()
    return {part.strip() for part in raw.strip("[]").split(",") if part.strip()}


def open_frames(store, project: str) -> list[dict]:
    """Every frame still carrying `unresolved:` — the anchors a thread can grow from."""
    out: list[dict] = []
    # in NAME order: `glob` returns the filesystem's order, and `sweep` breaks a tie between never-judged
    # frames by this list's order, so which frame was first in the judge's batch differed from machine to machine.
    for page in sorted(store.pages_dir.glob("frame-*.md")):
        head = _paths.read_frame_head(page)
        if project not in _projects_of(head):
            continue
        problem = _problem_of(head)
        outcome = _outcome_of(head)
        if problem and outcome.lower().startswith("unresolved:"):
            out.append({"name": page.stem, "session": _session_of(head),
                        "problem": problem, "outcome": outcome})
    return out


def already_threaded(store, frame_name: str) -> bool:
    """Is this open frame already a member of some thread? Threads are IMMUTABLE, so re-assembling one is
    spend on a result we already hold — and any wording drift mints a second page.
    """
    for p in store.pages_dir.glob("thread-*.md"):
        head = _paths.read_frontmatter(p)
        if f"'{frame_name}'" in head and not re.search(r"^status:\s*open\s*$", head, re.M):
            return True
    return False


def _open_thread_holding(store, names: set[str]) -> "Path | None":
    """The OPEN thread that already holds any of `names`, or `None`."""
    for p in store.pages_dir.glob("thread-*.md"):
        head = _paths.read_frontmatter(p).split("\n---", 1)[0]
        if not re.search(r"^status:\s*open\s*$", head, re.M):
            continue
        m = re.search(r"^members:\s*\[(.*)\]\s*$", head, re.M)
        held = {x.strip().strip("'\"") for x in (m.group(1).split(",") if m else []) if x.strip()}
        if held & names:
            return p
    return None


def merge_into(root, project: str, proposal: dict, members: list[dict], evidence: list[str]) -> "Path":
    """Write the thread, GROWING the open thread it continues when there is one."""
    from engram import rename as _rename
    from engram.store import Store
    store = Store(root)
    names = {m.get("name", "") for m in members} | set(proposal.get("members") or [])
    old = _open_thread_holding(store, names)
    if old is not None:
        mm = re.search(r"^members:\s*\[(.*)\]\s*$", _paths.read_frontmatter(old), re.M)
        have = {m.get("name") for m in members}
        for n in [x.strip().strip("'\"") for x in (mm.group(1).split(",") if mm else []) if x.strip()]:
            if n not in have:
                head = _paths.read_frame_head(store.pages_dir / f"{n}.md")
                members = [{"name": n, "outcome": _outcome_of(head) if head else "",
                            "session": _session_of(head) if head else ""}] + members
                have.add(n)
    page = write_thread(root, project, proposal, members, evidence)
    if old is not None and old.stem != page.stem:
        _rename.record(store, old.stem, page.stem)
        old.unlink(missing_ok=True)
    return page


#: Exits that are an ANSWER over a candidate set. The same set gives the same answer, so re-asking it
#: is spend on a result we already hold. `unavailable` is absent on purpose: it answered nothing.
_ANSWERED = frozenset({"no_candidates", "model_none", "single_member", "veto"})


def _signature(cands: list) -> str:
    """The candidate SET an answer was given over — NAMES only, order-free."""
    import hashlib
    return hashlib.sha256("\n".join(sorted(n for n, _h in cands)).encode()).hexdigest()[:16]


def sweep(root, project: str, llm_fn=None, cap: int = 3, stats: dict | None = None,
          deadline: float | None = None) -> list:
    """Judge the still-open frames of `project` against the sessions that FOLLOW them."""
    from datetime import datetime, timezone

    from engram import frames as _frames, session as _session
    from engram.store import Store

    store = Store(root)
    tally: dict = {} if stats is None else stats
    cfg = settings(root)
    starts = _session.started_at_all(root)
    arcs = _arcs(root, project, starts)
    ids = id_index(root, project)                    # one pass per sweep
    ctx = context_index(root)                        # the context graph, once per sweep

    def _judged(name: str) -> tuple[str, str]:
        head = _paths.read_frame_head(store.pages_dir / f"{name}.md").split("\n---", 1)[0]
        m = re.search(r"^judged:\s*([0-9a-f]{16})\s+(\S+)(?:\s+\S+)?\s*$", head, re.M)   # third field: the verdict
        return (m.group(1), m.group(2)) if m else ("", "")

    fresh = [f for f in open_frames(store, project) if not already_threaded(store, f["name"])]
    marks = {f["name"]: _judged(f["name"]) for f in fresh}
    groups: dict[tuple, list[dict]] = {}
    for f in fresh:
        sess, path = candidate_sessions(root, f, project, cfg=cfg, starts=starts, arcs=arcs, ids=ids)
        groups.setdefault((frozenset(sess), path), []).append(f)
    order = sorted(groups.items(), key=lambda kv: (
        kv[0][1] != "arc", all(marks[f["name"]][0] for f in kv[1]),
        min(marks[f["name"]][1] for f in kv[1])))
    from engram import llm as _llm
    made: list = []
    calls, spent, estimated, stopped = 0, 0, 0, False
    for (sess, path), members in order:
        cands, rungs = group_candidates(root, members, set(sess), path, cfg=cfg, starts=starts, stats=tally,
                                        ctx=ctx)
        if not ({n for n, _h in cands} - {f["name"] for f in members}):
            # Nothing but the open frames themselves: no model call, so no call and no tokens are
            # counted — the first build charged ~1k estimated tokens per empty group.
            tally["no_candidates"] = tally.get("no_candidates", 0) + len(members)
            continue
        sigs = {f["name"]: _signature([(n, h) for n, h in cands if n != f["name"]]) for f in members}
        todo = []
        # INSIDE the group too: never-judged first, then least-recently-judged — batched in page
        # order, a call cap would re-ask the same first `batch_size` frames of a growing group forever.
        for f in sorted(members, key=lambda f: (bool(marks[f["name"]][0]), marks[f["name"]][1])):
            if marks[f["name"]][0] == sigs[f["name"]]:
                tally["skipped_unchanged"] = tally.get("skipped_unchanged", 0) + 1
            else:
                todo.append(f)
        for k in range(0, len(todo), cfg["batch_size"]):
            chunk = todo[k:k + cfg["batch_size"]]
            if calls >= cap:
                break
            if deadline is not None and time.monotonic() >= deadline:
                tally["deadline_stop"] = tally.get("deadline_stop", 0) + 1
                stopped = True
                break
            b_cands, b_rungs = group_candidates(root, chunk, set(sess), path, cfg=cfg, starts=starts, ctx=ctx)
            est = (len(ASSEMBLE) + len(_render_candidates(b_cands, starts)) + 400 * len(chunk)) // 4 \
                + _BATCH_REPLY_TOKENS * len(chunk)
            predicted = max(est, spent // calls) if calls else est
            if spent + predicted > cfg["sweep_token_budget"]:
                tally["budget_stop"] = tally.get("budget_stop", 0) + 1
                stopped = True                         # stop the WHOLE sweep; `calls` stays the truth
                break
            per = [{} for _ in chunk]
            before = _llm.TOKENS_TOTAL
            made += judge_batch(root, chunk, project, b_cands, llm_fn=llm_fn, rungs=b_rungs, starts=starts,
                                stats=per)
            calls += 1
            estimated += est
            spent += max(0, _llm.TOKENS_TOTAL - before) or est      # a stub that counts nothing: the estimate
            for f, st in zip(chunk, per):
                why = st.get("exit", "unavailable")
                tally[why] = tally.get(why, 0) + 1
                if why in _ANSWERED or why == "written":
                    # the VERDICT rides on the stamp, so a `NONE` is auditable and an
                    # open thread's members are not re-judged over an unchanged candidate set.
                    verdict = {"model_none": "none", "no_candidates": "none", "single_member": "single",
                               "veto": "veto"}.get(why) or f"{st.get('status', 'closed')}:{st.get('thread', '?')}"
                    _page = store.pages_dir / f"{f['name']}.md"
                    _frames.stamp_metadata(_page, "judged",
                                           f"{sigs[f['name']]} {datetime.now(timezone.utc).isoformat(timespec='seconds')}"
                                           f" {verdict}")
                    # a veto's REASONS ride beside the stamp, written AFTER it; any other
                    # verdict removes them, because a reason describes one verdict.
                    _why = _why_line(st.get("veto") or []) if why == "veto" else ""
                    if _why:
                        _frames.stamp_metadata(_page, JUDGED_WHY_KEY, _why)
                        from engram import logs as _logs
                        _logs.get("threads").info("veto %s %s: %s", project, f["name"], _why)
                    else:
                        _frames.unstamp_metadata(_page, JUDGED_WHY_KEY)
        if calls >= cap or stopped:
            break
    tally["calls"] = calls
    tally["tokens_spent"] = spent
    tally["tokens_estimated"] = estimated
    if calls or made:
        from engram import logs as _logs
        _logs.get("threads").info(
            "sweep %s: %d thread(s) from %d call(s), %d tokens spent, over %d open frame(s) — %s", project,
            len(made), calls, spent, len(fresh), ", ".join(f"{k}={v}" for k, v in sorted(tally.items())))
    return made
