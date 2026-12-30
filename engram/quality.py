"""CORPUS QUALITY — the failures that exit 0."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import timedelta

#: 🔒 The ONE home for *"which fidelities can be framed"* — declared in `frames_gate`, read here.
#: They were two literals and disagreed by 22 sessions (see the tuple's own note).
from engram.frames_gate import FRAMABLE_FIDELITIES
from pathlib import Path

#: A session digested more than this long ago with no frames is a real gap rather than a race — the
#: framing lane is bounded and drains on the WORK lane's 300 s period.
UNFRAMED_GRACE_S = 3600

#: `failed-ask` records wait for trace enrichment and retire after `queue.ENRICH_MAX_MISSES` session
#: ends. Unmoved longer than this and the lane reports `wedged` while nothing is wrong with the lane.
STUCK_QUEUE_S = 6 * 3600


#: the most characters a fault's short line may be, numbers and names included.
BRIEF_MAX = 140


@dataclass(frozen=True)
class Fault:
    """One thing that is not working."""
    name: str
    count: int
    detail: str
    brief: str = field(kw_only=True)
    todo: str = field(kw_only=True)

    @property
    def line(self) -> str:
        """What a hook shows for this fault: its short line — or the whole detail when it has none."""
        return self.brief or self.detail

    @property
    def shortened(self) -> bool:
        """Does `line` say less than `detail`? Then whoever shows it owes the pointer to `engram doctor`."""
        return bool(self.brief) and self.brief != self.detail


#: the one thing to say when the fault is engram's own failure to look, not a state of the store.
#: and WHERE: the issues page of the repository the installer installs from (`PUBLIC` in `install.sh`). That
#: page is public and a row can carry an error's own text, so the reader is told to read the row before sending it.
ISSUES_URL = "https://github.com/ad-astra26/engram-public/issues"
TODO_REPORT = ("A defect in Engram, not in your store: nothing you run repairs it. Report this row"
               f" at {ISSUES_URL}"
               " (read it first: an error's text can name one of your files)"
               ".")


def fault_from_doc(doc: dict) -> Fault:
    """A fault as it was PUBLISHED (`health.publish`, the corpus checks' verdict) — the one reader of that
    shape.
    """
    return Fault(str(doc.get("name")), int(doc.get("count") or 0), str(doc.get("detail") or ""),
                 brief=str(doc.get("brief") or ""), todo=str(doc.get("todo") or ""))


def _pages(root: Path):
    from engram.store import Store
    try:
        return list(Store(root).pages())
    except Exception:                      # silent-ok: an unreadable store is `doctor`'s store check
        return []


#: How much of a page file the frontmatter checks may read. Frontmatter is the head of the file by
#: definition, and 4 KB is ~10x the longest we write — generous enough that a bound can never be the
#: reason a key is missed, small enough that the size of the BODY stops mattering.
_HEAD_BYTES = 4096


def _head(page) -> str:
    """The first `_HEAD_BYTES` of a page, for the checks that only need its FRONTMATTER."""
    from engram import paths as _paths
    path = getattr(page, "path", None)
    if path is None:
        return ""
    return _paths.read_head(path, _HEAD_BYTES)


def _unframed_todo() -> str:
    """The worker queues these itself, so the row says what happens and how to look; every number is the
    scheduler's own (`frames_gate`, `frames`), never retyped.
    """
    from engram import frames as _frames, frames_gate as _frames_gate
    return (f"Nothing to run: each upkeep cycle queues them, up to {_frames_gate.QUEUE_CEILING} waiting at a time, and the "
            f"model-work lane frames them within its token budget. `engram queue-framing --dry-run` lists the ones in "
            f"reach. One older than {_frames_gate.DEFAULT_DAYS} days is reached by `engram queue-framing --days <n>`; one "
            f"that used its {_frames.FRAMING_MAX_ATTEMPTS} framing attempts is not framed again.")


def _sessions_unframed(root: Path, pages) -> "Fault | None":
    """Sessions that have a discussion page and no `session-frame`."""
    from engram import frames_gate as _frames_gate
    if not _frames_gate.may_queue(root):
        return None
    framed, digested = set(), {}
    for p in pages:
        raw = _head(p)
        m = re.search(r"^session:\s*(\S+)", raw, re.M)
        if not m:
            continue
        if p.kind == "session-frame":
            framed.add(m.group(1))
        elif p.kind == "discussion":
            digested[m.group(1)] = p
    old = time.time() - UNFRAMED_GRACE_S
    stale = [(s, p) for s, p in digested.items()
             if s not in framed and getattr(p, "path", None) and p.path.stat().st_mtime < old]
    # a session whose framing RAN and found nothing (attempted, no segment judged, none remaining) has no
    # candidate to frame: it is not actionable, and counting it is what made two 1 KB pages look like lost work.
    # A session whose drafts FAILED still has segments remaining, so it stays counted.
    from engram import frames as _frames_q
    stale = [(s, p) for s, p in stale
             if not (_frames_q.framing_attempts(root, s) > 0 and not _frames_q.judged_keys(root, s)
                     and _frames_q.remaining(root, s) == 0)]

    def _fidelity(page) -> str:
        raw = _head(page)
        m = re.search(r"^fidelity:\s*(\S+)", raw, re.M)
        return m.group(1) if m else ""

    framable = [s for s, p in stale if _fidelity(p) in FRAMABLE_FIDELITIES]
    skipped = len(stale) - len(framable)
    if not framable:
        return None
    # ⚠️ The skipped ones are NAMED, never silently dropped — a quieter number
    # that hides what it excluded is the other failure mode, and the one this codebase calls a false
    # green.
    tail = (f" ({skipped} more are `prose-only`, `empty` or unstamped and are NOT framable by any "
            f"route — their tool record is gone)") if skipped else ""
    return Fault("sessions-unframed", len(framable),
                 f"{len(framable)} session(s) have a framable (`full` or `live`) discussion page and NO frames — typed "
                 f"engrams are never extracted from them, and threads cannot form above them{tail}",
                 brief=f"{len(framable)} session(s) have a framable discussion page and no frames",
                 todo=_unframed_todo())


def _frames_without_threads(root: Path, pages) -> "Fault | None":
    """Frames exist and no `thread` does."""
    frames = [p for p in pages if p.kind == "session-frame"]
    if len(frames) < 2 or any(p.kind == "thread" for p in pages):
        return None
    return Fault("frames-without-threads", len(frames),
                 f"{len(frames)} session-frame(s) and 0 threads — a thread needs >=2 RELATED frames "
                 f"from DIFFERENT sessions, so this is starved rather than merely empty",
                 brief=f"{len(frames)} session-frame(s) and 0 threads — thread formation is starved",
                 todo="Nothing to run: a thread needs two related frames from different sessions, and forms when they exist.")


def _queue_stuck(root: Path) -> "Fault | None":
    """A record whose RETIREMENT failed — never one still inside its window."""
    try:
        from engram import queue as _queue
        raw = _queue.pending(_queue.RAW)
    except Exception:                      # silent-ok: no queue dir is a normal fresh-store state
        return None
    now = time.time()
    unretired, unswept = [], []
    for rec in raw:
        if _queue.needs_enrichment(rec.get("type", "")):
            # waits on SESSION ENDS, so hours say nothing about it
            if int(rec.get("enrich_misses", 0)) >= _queue.ENRICH_MAX_MISSES:
                unretired.append(rec)
            continue
        at = str(rec.get("at") or "")[:19]
        try:
            age = now - time.mktime(time.strptime(at, "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            continue
        if age > STUCK_QUEUE_S:            # nothing gates this one but a fast tick
            unswept.append(rec)
    if not unretired and not unswept:
        return None
    bits = []
    if unretired:
        bits.append(
            f"{len(unretired)} record(s) at or past the retirement cap "
            f"({_queue.ENRICH_MAX_MISSES} session ends survived) and STILL pending — `complete()` "
            f"did not take, so they are immortal. Newest: "
            f"{', '.join(str(r.get('id'))[:8] for r in unretired[:3])}")
    if unswept:
        bits.append(
            f"{len(unswept)} record(s) needing NO enrichment unmoved for over "
            f"{STUCK_QUEUE_S // 3600}h — `sweep_promotable()` runs every fast tick, so wall time is "
            f"the right unit for these and it has elapsed")
    todo = []                                           # each part says its own, as each part has its own cause
    if unswept:
        todo.append("`engram lane-run fast` runs the sweep that moves a record waiting on nothing, and prints how many "
                    "it moved (`swept=`).")
    if unretired:
        from engram import logs as _logs
        todo.append(f"Nothing to run for a record past the cap: retiring is tried again at each session end. If the row "
                    f"stays, it is a defect in Engram: report it with the `queue` lines of `{_logs.log_file()}`.")
    return Fault("queue-stuck", len(unretired) + len(unswept), " · ".join(bits),
                 brief=f"{len(unretired) + len(unswept)} queue record(s) are stuck — pending past the retirement cap, or unmoved "
                       f"for over {STUCK_QUEUE_S // 3600}h",
                 todo=" ".join(todo))


def _swallowed_errors(root: Path) -> "Fault | None":
    """ERROR-level entries the code caught and kept going from, in the last 24h."""
    from engram import logs as _logs
    from engram import trace as _trace
    rows = _logs.recent_swallowed(hours=24)
    errs = [r for r in rows if str(r.get("level", "")).upper() == "ERROR"]
    kills = _logs.recent_kills(hours=24)                          # a killed cycle is lost work too
    if not errs and not kills:
        return None
    detail = (f"{len(errs)} ERROR-level failure(s) were swallowed in 24h — each one is work that "
              f"did not happen while the command that caused it returned success")
    if kills:
        detail += f" · {len(kills)} lane cycle(s) were killed at the ceiling: " + ", ".join(
            sorted({k['lane'] for k in kills}))
    lost = _trace.sessions_that_lost_lines(errs)
    if lost:
        named = ", ".join(f"{sid} ({n} line(s))" for sid, n in sorted(lost.items()))
        detail += (f" · TRACE LINES LOST — a session's trace is what its discussion page and every "
                   f"frame is built from: {named}")
    return Fault("swallowed-errors", len(errs) + len(kills), detail,
                 brief=f"{len(errs)} failure(s) were swallowed and {len(kills)} lane cycle(s) killed in 24h — work that did not "
                       f"happen",
                 todo=f"Read the ERROR lines of `{_logs.log_file()}`: each names the part that failed and what it was "
                      f"doing. Nothing to run: the row clears 24 h after the last one.")


def _lane_produces_nothing(root: Path, pages) -> "Fault | None":
    """Work is WAITING on a model that has never been called."""
    from engram import config as _config
    cfg = _config.load(root)
    if getattr(cfg, "profile", "minimal") != "full" or not getattr(cfg, "frames_enabled", False):
        return None
    waiting = _sessions_unframed(root, pages)
    if waiting is None:
        return None
    from engram import lanes as _lanes
    health = _lanes._llm_health(root)
    # ⚠️ `failed` is as damning as `unknown`, and for the same reason: the work cannot move. They are
    # reported separately because the REMEDY differs — a model that has never run may simply
    # be unwired, while one that fails needs its error read — but either way the lane produces nothing.
    if (health or {}).get("reachable") not in ("unknown", "failed"):
        return None
    return Fault("lane-produces-nothing", waiting.count,
                 f"the work lane has {waiting.count} session(s) awaiting frames and `profile=full`, "
                 f"but the model is `{(health or {}).get('reachable')}` "
                 f"({(health or {}).get('why') or 'no call has been made yet'}) — the "
                 f"lane is completing jobs that produce nothing. Frames are the basis of every typed "
                 f"engram, so this starves the whole layer above it.",
                 brief=f"the work lane has {waiting.count} session(s) awaiting frames and the model is "
                       f"`{(health or {}).get('reachable')}` — its jobs produce nothing",
                 todo="See the `model` row, and the `hooks` row above it: if `hooks` is red, that is the cause and not a second fault.")


EMPTY_SCAN_BYTES = 65536

SHELL_TRIAGE_GRACE_S = 3600

#: How much of the END of a page is read to find an `UNRECOVERABLE` acknowledgement, which is
#: APPENDED and therefore never in the head of a page larger than the bound above.
_ACK_SCAN_BYTES = 4096


_TURN_HEADING = re.compile(r"^###\s+\S+\s+·\s", re.M)


HOOK_FAILURE_WINDOW_S = 24 * 3600

#: Lines that mean a hook DID NOT DO ITS JOB. Deliberately narrow: the file also carries ordinary hook
#: output, and a fault that fires on that is noise.
_HOOK_FAILURE = re.compile(r"Traceback|Error\b|CRASHED|Exception", re.I)

#: `<ISO timestamp> <hook>: <message>` is the shape `hooks.log` lines carry.
_HOOK_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")


def hooks_log_file() -> Path:
    """`~/.engram/hooks.log` — the ONE definition, so the reader cannot look somewhere else."""
    from engram.paths import private_home_path
    return private_home_path() / "hooks.log"


#: `<stamp> <hook>: <message>` — the hook an entry names, as `cli._log_hook_failure` and the command shim write it.
_HOOK_ENTRY = re.compile(r"^\S+\s+([^\s:]+):\s?(.*)$")


def hook_failures_recent() -> "list[dict]":
    """Every entry of the hook log inside `HOOK_FAILURE_WINDOW_S` that holds a failure line, oldest first:
    `{at, hook, error, lines}`. An entry is a stamped line and the unstamped lines under it (a
    traceback); `lines` are its failure lines as the log holds them. `error` is the entry's last line
    that is not indented, without stamp and hook: for a traceback that is the line naming the exception
    — which need not be a failure line itself (a real entry ends `SystemExit: 0`), so the last FAILURE
    line would show `Traceback (most recent call last):` and say nothing. The ONE reading: the fault
    counts its lines, and the by-hand note (`byhand.hook_failures`) groups its entries, so the two
    cannot disagree. No log, or none in the window: `[]`.
    """
    import datetime
    try:
        text = hooks_log_file().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []                          # silent-ok: no hook log is the normal case on a fresh box
    cutoff = datetime.datetime.now(datetime.timezone.utc).timestamp() - HOOK_FAILURE_WINDOW_S
    entries: "list[dict]" = []
    current = None
    for line in text.splitlines():
        if _HOOK_LINE.match(line):
            current = None
            try:
                when = datetime.datetime.fromisoformat(line[:19]).replace(
                    tzinfo=datetime.timezone.utc).timestamp()
            except ValueError:
                continue
            if when >= cutoff:
                named = _HOOK_ENTRY.match(line)
                current = {"at": line[:19], "hook": named.group(1) if named else "",
                           "error": (named.group(2) if named else line[19:]).strip(), "lines": []}
        elif current is not None and line.strip() and not line[0].isspace():
            current["error"] = line.strip()               # a traceback's last line at the margin names the exception
        if current is not None and _HOOK_FAILURE.search(line):
            if not current["lines"]:
                entries.append(current)
            current["lines"].append(line)
    return entries


def _hook_failures(root: Path) -> "Fault | None":
    """Hook crashes, READ BACK."""
    path = hooks_log_file()
    lines = [line for entry in hook_failures_recent() for line in entry["lines"]]
    if not lines:
        return None
    recent, latest = len(lines), lines[-1].strip()[:160]
    return Fault("hook-failures", recent,
                 f"{recent} hook failure line(s) in the last {int(HOOK_FAILURE_WINDOW_S // 3600)}h — "
                 f"hooks run OUTSIDE the daemon so these reach no journal and no swallowed log. "
                 f"Latest: {latest}",
                 brief=f"{recent} hook failure line(s) in the last {int(HOOK_FAILURE_WINDOW_S // 3600)}h, outside the daemon's journal",
                 todo=f"Read `{path}`: each line names the hook and its error. `engram doctor hook-failures` groups "
                      f"them by hook and says what is missing while each fails. A hook that keeps failing is a defect "
                      f"in Engram: report its line. The row clears {int(HOOK_FAILURE_WINDOW_S // 3600)} h after the last one.")


#: How far tier 2 may lag tier 1 before it is a fault. TWO slow ticks: the slow lane is hourly BY
#: DESIGN, so firing on a one-hour lag would be a permanent red — and a permanent red is skipped
#: exactly when it matters.
DEFERRED_INDEX_GRACE_S = 2 * 3600


def _deferred_index_stale(root: Path, pages) -> "Fault | None":
    """The tier-2 indexes the write path DEFERS — is anything actually building them?"""
    from engram.store import Store, UNSEARCHED, namespace_of as _ns_of
    store = Store(root)
    kinds_with_pages = {p.kind for p in pages}
    behind: list[str] = []
    for ns in UNSEARCHED:
        if not any(_ns_of(k) == ns for k in kinds_with_pages):
            continue                       # nothing to build is not the same fact as failing to
        tier1, tier2 = store.index_path_for(ns), store.keyword_index_path_for(ns)
        if not tier1.exists():
            continue                       # nothing has indexed this namespace at all yet
        if not tier2.exists():
            behind.append(f"{ns} (never built)")
            continue
        lag = tier1.stat().st_mtime - tier2.stat().st_mtime
        if lag > DEFERRED_INDEX_GRACE_S:
            behind.append(f"{ns} ({lag / 3600:.1f}h behind)")
    if not behind:
        return None
    return Fault("deferred-index-stale", len(behind),
                 f"{len(behind)} deferred keyword index(es) are not being built: "
                 f"{', '.join(behind)}. The write path defers these to the daemon's slow lane "
                 f"; if nothing builds them the deferral has become a DELETION and "
                 f"`engram transcript --search` silently loses its fallback tier.",
                 brief=f"{len(behind)} deferred keyword index(es) are not being built",
                 todo="`engram reindex` builds them now.")


def is_empty_shell(path: Path) -> bool:
    """Does this page CLAIM to be a verbatim transcript and carry nothing? The ONE definition."""
    from engram import frames as _frames
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(EMPTY_SCAN_BYTES)
            fh.seek(0, 2)
            size = fh.tell()
            tail = ""
            if size > EMPTY_SCAN_BYTES:
                fh.seek(max(0, size - _ACK_SCAN_BYTES))
                tail = fh.read()
    except OSError:
        return False                       # silent-ok: an unreadable page is `doctor`'s store check
    if not _TURN_HEADING.search(head):
        return False
    if "UNRECOVERABLE" in head or "UNRECOVERABLE" in tail:
        return False
    return not any(text.strip() for _role, text in _frames.turns_from_page(head))


def _discussion_pages_empty(root: Path, pages) -> "Fault | None":
    """Discussion pages that exist, seal, and lint clean — while carrying NOTHING."""
    empty: list[str] = []
    for page in pages:
        if page.kind != "discussion" or page.path is None:
            continue
        if is_empty_shell(page.path):
            empty.append(page.name)
    if not empty:
        return None
    return Fault("discussion-pages-empty", len(empty),
                 f"{len(empty)} discussion page(s) carry no readable turns — the session was NOT "
                 f"captured, so frames and every typed engram above them are starved and will report "
                 f"success while producing nothing. Newest: "
                 f"{', '.join(sorted(empty)[:2])}{' …' if len(empty) > 2 else ''}.",
                 brief=f"{len(empty)} discussion page(s) carry no readable turns — those sessions were not captured",
                 todo=("`engram session-catchup` refills them from the transcripts that still exist; if new sessions keep "
                       "arriving empty, the `hooks` row above says whether capture is wired."))


ROW_PASS_BUDGET_MS = 5_000

ROW_PASS_SAMPLE = 5

#: How far back `_row_pass_expensive` looks for its `ROW_PASS_SAMPLE`. ⚖️ A week: the write path rebuilds
#: on every save — many a day — so a week holds the sample in normal operation, and a pass older than that describes a
#: corpus that has since moved. ⛔ Never "whatever the current telemetry file holds", which a rotation chooses.
ROW_PASS_WINDOW = timedelta(days=7)

ROW_PASS_BUDGETS: "dict[bool, float | None]" = {
    False: ROW_PASS_BUDGET_MS,
    True: None,                  # the daemon's deep pass — see below
}

ROW_PASS_UNBUDGETED: "dict[bool, str]" = {
    True: ("deliberately un-budgeted: the deep pass streams the unsearched pages instead of caching their term "
           "counts, trading time for the daemon's memory ceiling, and its cost has not been profiled into parts. "
           "A budget invented from the observed median would only ratify the status quo."),
}


CHARS_PER_TOKEN = 4

#: How many recorded calls an op needs before its output is a budget claim rather than weather.
#: (`ROW_PASS_SAMPLE`'s argument, one module over: a single long call is not a corpus.)
OP_BUDGET_SAMPLE = 20


def _op_budget_too_small(root: Path) -> "Fault | None":
    """Does any op WRITE MORE than the budget its own timeout is derived from?"""
    from engram import llm as _llm
    offenders = []
    for op, (p90_chars, n) in sorted(_llm._p90_output_chars(root).items()):
        budget = _llm.output_chars_for(op, root)
        if p90_chars > budget:
            offenders.append((op, budget, p90_chars, n))
    if not offenders:
        return None
    detail = " · ".join(
        f"`{op}` is declared {budget:,} chars against a measured p90 of {p90:,.0f} "
        f"({p90 / budget:.1f}x, n={n})" for op, budget, p90, n in offenders)
    return Fault(
        name="op-budget-too-small", count=len(offenders),
        detail=(f"{detail} — `llm.timeout_for` derives each call's timeout from this budget, so "
                f"these calls are killed mid-write and the caller reports success. The sizes are "
                f"MEASURED on the slow lane, so this means that measurement is missing or stale"),
        brief=f"{len(offenders)} model operation(s) have an output budget below what they write — their calls are killed mid-write",
        todo=_measure_todo())


def _measure_todo() -> str:
    """"""
    from engram import lanes as _lanes
    return (f"`engram {_lanes.by_hand(_lanes.SLOW)}` runs one upkeep cycle here, which measures what each operation "
            f"writes (no model call). The row clears when the measured size covers it.")


def _capped_todo(root: Path, ops: "list[str]") -> str:
    """The ONE setting that caps each of these ops, what it is now, and the command that raises it
    (`config-set` reaches a section's setting; this row used to name the file, because no command could
    write it). A lookup's cap is a constant (`llm.LOOKUP_MAX_OUTPUT_TOKENS`), so a row may not send a
    reader to a setting for it.
    """
    from engram import llm as _llm
    caps: dict[str, int] = {}
    for op in ops:
        tier = _llm.OP_TIER.get(op)
        if not tier or _llm.OP_NEEDS.get(op, "") == "lookup":
            continue
        try:
            caps[f"{tier}_max_output_tokens"] = _llm.max_output_tokens(op, root)
        except ValueError:      # silent-ok: a cap nobody can read fails every call of the op by name; this row names no number for it
            continue
    clears = "The row clears 24 h after the last capped reply."
    if not caps:
        return f"Nothing to raise: a lookup's cap is fixed, and an answer that long is the model running away. {clears}"
    named = " / ".join(f"`engram config-set llm.{key} <tokens>` ({now:,} now)" for key, now in sorted(caps.items()))
    return (f"If these answers are really that long, raise the cap: {named}; the next cycle reads it. If they are "
            f"not, the model is running away and the cap is doing its job. {clears}")


#: how many replies of ONE op must hit the cap within 24 h before sessions are warned. A cap that is too
#: small shows as a reply capped again and again; a single one is a model that ran on once, with the cap doing its work.
CAPPED_WARNS_AT = 2


def _replies(n: int) -> str:
    """`1 model reply`, `3 model replies`."""
    return f"{n} model {'reply' if n == 1 else 'replies'}"


def _op_output_capped(root: Path, noted: "list[Fault] | None" = None) -> "Fault | None":
    """How often did each op hit its OUTPUT CAP in the last 24h?"""
    from datetime import datetime, timedelta
    from engram import telemetry as _telemetry
    from engram.store import Store
    start = datetime.now() - timedelta(hours=24)
    calls: dict[str, int] = {}
    capped: dict[str, int] = {}
    # every file the 24 h reach: just after a rotation the current file holds part of them.
    for r in _telemetry.read_history(Store(root), having=('"llm"',), since=start):
        if r.get("event") != "llm" or not r.get("op"):                # the window is the reader's
            continue
        op = str(r["op"])
        calls[op] = calls.get(op, 0) + 1
        if r.get("finish") == "length":
            capped[op] = capped.get(op, 0) + 1
    once = {op: n for op, n in capped.items() if n < CAPPED_WARNS_AT}
    if noted is not None and once:
        noted.append(Fault(
            name="op-output-capped", count=sum(once.values()),
            detail=" · ".join(f"`{op}` hit its output cap on {n} of {calls[op]} call(s)" for op, n in sorted(once.items()))
                   + f" in 24h — said here, and no session is warned of it unless it happens {CAPPED_WARNS_AT} times in 24h",
            brief=f"{_replies(sum(once.values()))} hit the output cap in 24h",
            todo="Nothing to run: an operation capped once is a model that wrote on once, and the cap stopped it. "
                 "A capped reply leaves this row after 24 hours."))
    capped = {op: n for op, n in capped.items() if op not in once}          # one capped reply warns nobody
    if not capped:
        return None
    detail = " · ".join(f"`{op}` hit its output cap on {n} of {calls[op]} call(s)" for op, n in sorted(capped.items()))
    return Fault(
        name="op-output-capped", count=sum(capped.values()),
        detail=f"{detail} in 24h — a capped reply is discarded, so each is an answer paid for and not used",
        brief=f"{_replies(sum(capped.values()))} hit the output cap in 24h and {'was' if sum(capped.values()) == 1 else 'were'} discarded",
        todo=_capped_todo(root, sorted(capped)))


def _row_pass_expensive(root: Path) -> "Fault | None":
    """Has a full row pass stopped being cheap?"""
    from datetime import datetime
    from engram import telemetry as _telemetry
    from engram.store import Store, REBUILD_EVENT
    # the last `ROW_PASS_SAMPLE` passes inside a STATED window, from every file it reaches. This read the
    # current file alone, so a rotation could leave fewer than the sample and the alarm read "not judged" — quiet,
    # not clean. Too few inside the window is still "not judged", below; now it means too few passes, not a rotation.
    since = datetime.now() - ROW_PASS_WINDOW
    rows = [r for r in _telemetry.read_history(Store(root), having=(f'"{REBUILD_EVENT}"',), since=since)
            if r.get("event") == REBUILD_EVENT]                      # the window is the reader's
    for kind, budget in ROW_PASS_BUDGETS.items():
        if budget is None:
            continue                     # declared un-budgeted, with its reason in ROW_PASS_UNBUDGETED
        # 🔑 The sample is drawn from ONE population. Filtering after taking the last N would let
        # the other kind decide how much evidence this one gets (the mixed-sample flap again).
        mine = [r for r in rows if bool(r.get("deep")) is kind]
        costs = [float(r["row_ms"]) for r in mine if isinstance(r.get("row_ms"), (int, float))]   # the week's passes
        if len(costs) < ROW_PASS_SAMPLE:
            continue                     # not enough evidence to claim anything — and it says so
        costs.sort()
        median = costs[len(costs) // 2]
        if median <= budget:
            continue
        n_rows = next((r.get("rows") for r in reversed(mine) if r.get("rows")), "?")
        where = "write path (deep=False)" if kind is False else "deep pass (deep=True)"
        return Fault(
            name="row-pass-expensive", count=int(median),
            detail=(f"the {len(costs)} {where} index rebuilds of the last {ROW_PASS_WINDOW.days} days cost a "
                    f"median {median:.0f} ms of "
                    f"CPU over {n_rows} rows, against a {budget:.0f} ms budget (ratified at 1.30 s "
                    f"for 1,476 rows, measured on the write path). Exact incremental row recomputation "
                    f"was left OPEN *while a full row pass costs "
                    f"1.3 s*. That condition has now flipped: build it, or re-ratify the budget with "
                    f"the new measurement. ⚖️ Other pass kinds are judged separately or declared "
                    f"un-budgeted; this verdict is about {where} alone."),
            brief=f"{where} index rebuilds cost a median {median:.0f} ms of CPU, over the {budget:.0f} ms budget",
            todo=TODO_REPORT)
    return None


def _unreadable_pages(root: Path) -> "Fault | None":
    """Pages the store EXCLUDES because it cannot classify them — said by name."""
    from engram.store import Store
    try:
        bad = Store(root).unreadable_pages()
    except Exception as exc:  # silent-ok: REPORTED as a Fault carrying the exception; a diagnostic may not die
        return Fault("unreadable-pages", 1, f"the unreadable-pages sweep itself RAISED: {exc}",
                     brief="the unreadable-pages sweep raised and could not run",
                     todo=TODO_REPORT)
    if not bad:
        return None
    listed = " · ".join(f"`{name}` ({why})" for name, why in bad[:5]) + (" …" if len(bad) > 5 else "")
    return Fault("unreadable-pages", len(bad),
                 f"{len(bad)} page(s) cannot be classified and are EXCLUDED from every walk — the "
                 f"store keeps the file and every walk keeps working, but nothing derived (index, "
                 f"wiki, threads, superarc) can see them until they are repaired or regenerated: "
                 f"{listed}",
                 brief=f"{len(bad)} page(s) cannot be classified and are excluded from every walk",
                 todo="`engram repair --dry-run` lists what it would set aside. `engram repair` moves each page to "
                      "`<name>.md.torn` beside it and seals that it did: nothing is deleted, and the bytes are in that "
                      "file. `engram doctor unreadable-pages` writes how to bring a page back by hand.")


LOSS_WARNED_DAYS = 30


def _typed_in(adapter, hosts: "set[str]") -> "dict[str, list[str]]":
    """What the terminal's own prompt log holds for these host ids — ONE pass over it, and none when nobody
    asks.
    """
    typed: "dict[str, list[str]]" = {}
    if adapter is None or not hosts:
        return typed
    try:
        for row in adapter.prompt_history():
            if row.get("session") in hosts:
                typed.setdefault(row["session"], []).append(str(row.get("text") or ""))
    except Exception as exc:                  # noqa: BLE001 — an unreadable log excuses nobody: they stay counted
        from engram import logs as _logs
        _logs.swallowed("quality", "reading the terminal's prompt log", exc, advisory=True)
        return {}
    return typed


def _now() -> float:
    """The clock the waiting limit is read against."""
    return time.time()


def waiting_limit_s(root: Path, queued: int) -> float:
    """How long a recoverable session may wait for its page before that is a fault: one hourly period for
    each `daemon.CATCHUP_PER_TICK` sessions the cycle has to page, and one more of slack.
    """
    import math
    from engram import config as _config
    from engram.daemon import CATCHUP_PER_TICK
    return float(_config.load(root).daemon_interval) * (math.ceil(max(1, queued) / CATCHUP_PER_TICK) + 1)


def _over_since(s, kept: "Path | None") -> "float | None":
    """Since when a recoverable session has been waiting: its sealed end, or, for one that has none (a
    crash, a kill), the last write to what holds its turns. `None`: it cannot be read, and the session
    is then not given the wait.
    """
    import datetime
    if s.end:
        if "T" not in s.end:
            return None
        try:
            return datetime.datetime.fromisoformat(s.end.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None                       # silent-ok: an end that is no time gives no wait; the session stays a fault
    try:
        return kept.stat().st_mtime if kept is not None else None
    except OSError:
        return None                           # silent-ok: its record cannot be read; no wait is given, the fault speaks


def sessions_without_page(root: Path) -> dict:
    """Sessions that are OVER and that no discussion page names."""
    from engram import digest as _digest, session as _session, trace as _trace
    from engram.chain import Chain
    from engram.store import Store
    chain = Chain(Store(root).chain_path("session"))
    have = _digest.captured_sessions(Store(root))
    recoverable, nothing_kept = [], []
    since: dict = {}                          # session id -> since when it waits (`_over_since`)
    try:
        from engram.advise import adapters as _adapters
        adapter = _adapters.get()
    except Exception as exc:                  # noqa: BLE001 — without an adapter only the trace can say recoverable
        from engram import logs as _logs
        _logs.swallowed("quality", "loading the terminal adapter", exc, advisory=True)
        adapter = None
    every = list(_session.sessions_from(chain))
    terminal_id = {x.id: x.alias for x in every if x.alias}
    for s in every:
        head = (_session.chain_of(chain, s.id) or [s.id])[0]
        # A page names its session by ENGRAM's id, or — a page rebuilt from the terminal's prompt log — by the
        # TERMINAL's id for it. Either holds the session: read one way only, a session `engram backfill-prompts` had
        # just paged was still counted as lost, and the command its own row names could never clear the row.
        if {s.id, head, terminal_id.get(s.id), terminal_id.get(head)} & have:
            continue
        if not _session.is_over(root, s):
            continue
        p = _trace.path_for(s.id)
        if p.exists():
            if _trace._has_turns(p):
                recoverable.append(s)
                since[s.id] = _over_since(s, p)
            continue                          # an empty trace: nothing was said, no page owed
        tx = None
        if adapter is not None and s.alias:
            try:
                tx = adapter.transcript_for(s.alias)
            except Exception as exc:          # noqa: BLE001
                from engram import logs as _logs
                _logs.swallowed("quality", f"finding the transcript of {s.id[:8]}", exc, advisory=True)
        if tx:
            recoverable.append(s)
            since[s.id] = _over_since(s, Path(tx))
        else:
            nothing_kept.append(s)
    limit, now = (waiting_limit_s(root, len(recoverable)) if recoverable else 0.0), _now()
    waiting = [s for s in recoverable if since.get(s.id) is not None and now - since[s.id] < limit]
    recoverable = [s for s in recoverable if s not in waiting]
    typed = _typed_in(adapter, {s.alias for s in nothing_kept if s.alias})
    import datetime
    warned_since = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
                    - datetime.timedelta(days=LOSS_WARNED_DAYS)).isoformat()
    lost_new, lost_old = [], []
    for s in nothing_kept:
        lines = typed.get(s.alias) or []
        if lines and all(adapter.runs_locally(t) for t in lines):
            continue                          # only local commands were typed — nothing was said, no page owed
        when = s.end or s.start or ""         # the item's own date: when it was over; undated, it stays a warning
        if not when or when >= warned_since:
            lost_new.append(s)
        else:
            lost_old.append(s)
    return {"recoverable": recoverable, "waiting": waiting, "lost": lost_new, "lost_old": lost_old}


def _paged_a_cycle() -> str:
    """*N a cycle*, read from the worker's own constant: typed by hand it was a second home for that
    number.
    """
    from engram.daemon import CATCHUP_PER_TICK
    return f"{CATCHUP_PER_TICK} a cycle"


def _sessions_without_page(root: Path, past: "list[Fault] | None" = None,
                           waiting: "list[Fault] | None" = None) -> "Fault | None":
    """The fault over `sessions_without_page`: the recoverable and the ones lost within `LOSS_WARNED_DAYS`
    hold it. A loss older than that is no longer a warning: it is handed to `past`, the rows the doctor
    alone shows. A recoverable session still inside `waiting_limit_s` is no fault either: it is handed
    to `waiting`.
    """
    found = sessions_without_page(root)
    if waiting is not None and found["waiting"]:
        ids = [s.id[:8] for s in found["waiting"]]
        n = len(ids)
        waiting.append(Fault(
            "sessions-without-page", n,
            f"{n} finished session{' waits' if n == 1 else 's wait'} for {'its' if n == 1 else 'their'} page "
            f"({', '.join(ids[:5])}{' …' if n > 5 else ''})",
            brief=f"{n} finished session(s) wait for a page",
            todo=f"Nothing to run: the hourly cycle writes {'it' if n == 1 else 'them'}, {_paged_a_cycle()}."))
    recoverable = [s.id[:8] for s in found["recoverable"]]
    lost_new, lost_old = [s.id[:8] for s in found["lost"]], found["lost_old"]
    if past is not None and lost_old:
        past.append(Fault(
            "sessions-without-page", len(lost_old),
            f"{len(lost_old)} session(s) are over and no page holds them, each lost more than {LOSS_WARNED_DAYS} days "
            f"ago with no trace and no transcript ({', '.join(s.id[:8] for s in lost_old[:5])}"
            f"{' …' if len(lost_old) > 5 else ''})",
            brief=f"{len(lost_old)} session(s) were lost more than {LOSS_WARNED_DAYS} days ago",
            todo="Nothing brings one back but its transcript or your own prompts: `engram doctor "
                 "sessions-without-page` lists each with what is left of it."))
    if not recoverable and not lost_new:
        return None
    bits = []
    if recoverable:
        bits.append(f"{len(recoverable)} recoverable — catch-up owes them a page ({', '.join(recoverable[:5])})")
    if lost_new:
        bits.append(f"{len(lost_new)} LOST in the last {LOSS_WARNED_DAYS} days with no trace and no transcript "
                    f"({', '.join(lost_new[:5])})")
    # one sentence per part that is there. Both routes for a lost one exist: the hourly cycle pages a session
    # whose transcript is back, and the prompt log can rebuild a prompts-only page.
    todo = []
    if recoverable:
        todo.append(f"Nothing to run for the recoverable: the hourly cycle writes their pages, {_paged_a_cycle()}.")
    if lost_new:
        todo.append("For a lost one there are two ways back, its transcript put back or `engram backfill-prompts`: "
                    "`engram doctor sessions-without-page` lists each session with what is left of it.")
    return Fault("sessions-without-page", len(recoverable) + len(lost_new),
                 "sessions are over with no discussion page: " + "; ".join(bits),
                 brief=f"{len(recoverable) + len(lost_new)} session(s) are over with no discussion page",
                 todo=" ".join(todo))


#: how many tool calls in a day, with no verdict harvested for any, make a starving harvest rather than a quiet day.
VERDICTS_MIN_CALLS = 20
VERDICTS_WINDOW_S = 86400.0


def _verdicts_not_harvested(root: Path) -> "Fault | None":
    """Tool calls were recorded in the last day and the `Stop` harvest gave NONE of them a verdict."""
    import time
    from engram import trace as _trace
    now, calls, verdicts = time.time(), 0, 0
    d = _trace.trace_dir()
    for p in (d.glob("*.jsonl") if d.is_dir() else ()):
        try:
            if now - p.stat().st_mtime > VERDICTS_WINDOW_S:
                continue
        except OSError:
            continue                          # silent-ok: a trace removed while we listed — nothing to count
        rec = _trace.recorded(p.stem)
        calls, verdicts = calls + len(rec.tools), verdicts + len(rec.outcomes)
    if calls < VERDICTS_MIN_CALLS or verdicts:
        return None
    return Fault("verdicts-not-harvested", calls,
                 f"{calls} tool call(s) were recorded in the last 24 h and the transcript harvest gave a verdict to NONE "
                 f"of them — command mining and command confirmation are starving",
                 brief=f"{calls} tool call(s) in 24 h got no verdict from the transcript harvest",
                 todo="Read `~/.engram/hooks.log` for the `Stop` hook's lines.")


def _saves_not_derived(root: Path) -> "Fault | None":
    """What saves OWE (the index row, links, context) has waited longer than `pending.STALE_S`: the fast
    lane or the detached drain is not running. A queue nobody drains is a failure, never silence — the
    pages stay findable (recall reads them directly) but the derived views go stale.
    """
    from engram import pending as _pending
    age = _pending.oldest_age_s(root)
    if age is None or age < _pending.STALE_S:
        return None
    n = len(_pending.pending_pages(root))
    return Fault("saves-not-derived", n,
                 f"{n} saved page(s) still owe their index row/links/context — the oldest for {age / 60:.0f} min; the "
                 f"fast lane drains them every cycle (is the daemon running?)",
                 brief=f"{n} saved page(s) still owe their index row, links or context — the oldest for {age / 60:.0f} min",
                 todo="`engram derive-pending` does it now.")


def _duplicate_missed(root: Path) -> "Fault | None":
    """A duplicate a save's indexed check let through, named by the drain's full comparison. Open while
    BOTH pages still exist: merging them (`engram dedupe PAGE --into SURVIVOR`, lossless or refused) is
    what handles it. How often the check agreed with the full comparison rides on the message, so the
    misses are read beside how many saves were audited.
    """
    import json as _json
    from engram import authoring as _authoring
    from engram.store import Store
    st = Store(root)
    p = st.root / _authoring.DEDUP_MISSES
    if not p.exists():
        return None
    open_: list[dict] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            m = _json.loads(line)
        except ValueError:
            continue                                   # silent-ok: a torn line costs one record, never the fault
        if all((st.pages_dir / f"{m.get(k)}.md").exists() for k in ("page", "duplicate")):
            open_.append(m)
    if not open_:
        return None
    try:
        a = _json.loads((st.root / _authoring.DEDUP_AUDIT).read_text(encoding="utf-8"))
        rate = (f" · the indexed check agreed with the full comparison on {a.get('agreed', 0)} of "
                f"{a.get('audits', 0)} audited saves")
    except (OSError, ValueError):
        rate = ""                                      # silent-ok: no counter yet — the misses still stand on their own
    first = open_[0]
    return Fault("duplicate-missed", len(open_),
                 f"{len(open_)} duplicate(s) a save's check let through — e.g. [[{first['page']}]] repeats "
                 f"[[{first['duplicate']}]] ({first.get('score')}){rate}",
                 brief=f"{len(open_)} duplicate(s) got through a save's check and are not merged",
                 todo=f"`engram dedupe {first['page']} --into {first['duplicate']}` shows whether the merge loses nothing; "
                      f"add `--apply` to do it. A refusal lists what the kept page lacks and how to add it first.")


def _given_up(root: Path, noted: "list[Fault] | None") -> None:
    """What used all its attempts and is no longer tried, said by CAUSE. Information, never a fault: the
    cap is the loop's bound doing its work. What a reader needs is whether the model ever looked: a
    record the model answered *nothing was settled* three times is finished; one charged before causes
    were kept is unknown.
    """
    if noted is None:
        return None
    from engram import frames as _frames
    found = _frames.given_up(root)
    said = []
    for group, word in (("sessions", "session"), ("frames", "frame")):
        tried = [a for attempts in found[group].values() for a in attempts]
        if not tried:
            continue
        by: dict[str, int] = {}
        for a in tried:
            by[a.get("why", _frames.NOT_KEPT)] = by.get(a.get("why", _frames.NOT_KEPT), 0) + 1
        last = max((a.get("at") or "" for a in tried), default="")
        causes = ", ".join(f"{n} × {_frames.ATTEMPT_CAUSES.get(c, c)}" for c, n in sorted(by.items(), key=lambda x: -x[1]))
        said.append(f"{len(found[group])} {word}(s): {causes}" + (f"; last tried {last}" if last else ""))
    if said:
        total = len(found["sessions"]) + len(found["frames"])
        noted.append(Fault(
            name="given-up", count=total,
            detail=f"used all {_frames.FRAMING_MAX_ATTEMPTS} attempts and are no longer tried, by the cause of each "
                   f"attempt — " + " · ".join(said),
            brief=f"{total} record(s) used all their attempts and are no longer tried",
            todo="Nothing to run where the model looked and found nothing. To give all of them another round: "
                 "`engram reframe --given-up --reason \"<why>\"`."))
    return None


def faults(root: Path, pages=None, *, past: "list[Fault] | None" = None,
           waiting: "list[Fault] | None" = None, noted: "list[Fault] | None" = None) -> list[Fault]:
    """Every corpus-quality fault, cheapest first. Empty list = nothing to report."""
    pages = _pages(root) if pages is None else pages
    out = []
    # 🔑 NAMED, not anonymous. A check that dies has to be able to say WHICH check died,
    # and a bare lambda cannot.
    checks = (("unreadable-pages", lambda: _unreadable_pages(root)),   # first: it blinds the rest
              ("hook-failures", lambda: _hook_failures(root)),
              ("deferred-index-stale", lambda: _deferred_index_stale(root, pages)),
              ("discussion-pages-empty", lambda: _discussion_pages_empty(root, pages)),
              ("sessions-unframed", lambda: _sessions_unframed(root, pages)),
              ("frames-without-threads", lambda: _frames_without_threads(root, pages)),
              ("lane-produces-nothing", lambda: _lane_produces_nothing(root, pages)),
              ("sessions-without-page", lambda: _sessions_without_page(root, past, waiting)),
              ("queue-stuck", lambda: _queue_stuck(root)),
              ("row-pass-expensive", lambda: _row_pass_expensive(root)),
              ("op-budget-too-small", lambda: _op_budget_too_small(root)),
              ("op-output-capped", lambda: _op_output_capped(root, noted)),
              ("given-up", lambda: _given_up(root, noted)),
              ("verdicts-not-harvested", lambda: _verdicts_not_harvested(root)),
              ("saves-not-derived", lambda: _saves_not_derived(root)),
              ("duplicate-missed", lambda: _duplicate_missed(root)),
              ("swallowed-errors", lambda: _swallowed_errors(root)))
    for name, check in checks:
        try:
            f = check()
        except Exception as exc:
            from engram import logs as _logs
            _logs.swallowed("quality", f"running the {name!r} corpus check", exc, advisory=False)
            out.append(Fault(name=f"check-failed:{name}", count=1,
                             detail=(f"the `{name}` quality check RAISED and could not run: "
                                     f"{type(exc).__name__}: {exc}. Its subject is therefore "
                                     f"UNMEASURED — not clean."),
                             brief=f"the `{name}` quality check raised and could not run — its subject is unmeasured",
                             todo=TODO_REPORT))
            continue
        if f:
            out.append(f)
    return out


#: What `doctor` CANNOT check on an installed engram, said out loud.
NOT_CHECKED_HERE = (
    "this report checks your installation and your store. It does NOT check engram's own code: that is "
    "tested before a release, not on your machine.")
