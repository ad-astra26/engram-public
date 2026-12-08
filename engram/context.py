"""THE CONTEXT — the top-level knowledge object, and it HAS engrams. ·."""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

#: Where a context came from. A real distinction the checkpoint already knows, so it earns a path
#: segment and lets the advisor read only the relevant pool.
SRC_PROMPT, SRC_COMMAND, SRC_FAILURE = "prompt", "command", "failure"

SRC_SEED = "seed"

SRC_ASK = "ask"
#: Sources that name something that ACTUALLY HAPPENED. `SRC_SEED` is excluded on purpose (above): it
#: is generated, not observed, and filing a generated ask as real would be a lie in the one place the
#: store cannot afford one.
SOURCES = (SRC_PROMPT, SRC_COMMAND, SRC_FAILURE, SRC_ASK)

#: Hash prefix length for sharding. Pure file-count hygiene — 256 buckets, no semantic meaning.
SHARD = 2

ASK_MAX = 140


def normalise(ask: str) -> str:
    """The canonical form of an ask — what identity and dedup are computed over."""
    return " ".join(re.sub(r"\s+", " ", (ask or "").strip()).lower().split())


def ask_hash(ask: str) -> str:
    """An interpretation's own hash — the O(1) exact-repeat key (Q1 R5)."""
    return hashlib.sha256(normalise(ask).encode("utf-8")).hexdigest()[:16]


@dataclass
class Interpretation:
    """One phrasing of the same need — a weighted subnode of a context."""

    ask: str
    hash: str = ""
    answers: list[str] = field(default_factory=list)
    disputed: dict[str, dict] = field(default_factory=dict)
    proposed: dict[str, dict] = field(default_factory=dict)
    at: str = ""
    tool: str = ""
    cmd: str = ""
    raw: str = ""
    src: str = SRC_PROMPT

    def __post_init__(self) -> None:
        self.hash = self.hash or ask_hash(self.ask)

    def as_dict(self) -> dict:
        answers: list = []
        for name in self.answers:
            if name in self.disputed:
                answers.append({"engram": name, "disputed": self.disputed[name]})
            else:
                answers.append(name)          # undisputed links stay plain — most of them, forever
        d = {"ask": self.ask, "hash": self.hash, "answers": answers, "at": self.at,
             "src": self.src}
        # Emitted ONLY when non-empty. `proposed` is a new key on a sealed, synced node: writing it
        # unconditionally would rewrite every existing node on its next save — a reseal storm and a
        # diff across the whole store for a field none of them use.
        if self.proposed:
            d["proposed"] = self.proposed
        for k in ("tool", "cmd", "raw"):
            if getattr(self, k):
                d[k] = getattr(self, k)
        return d


@dataclass
class Context:
    """A context node: one need, many interpretations, each with its own answers."""

    id: str
    src: str = SRC_PROMPT
    interpretations: list[Interpretation] = field(default_factory=list)
    created: str = ""
    attempts: list[dict] = field(default_factory=list)

    def find(self, ask: str) -> Interpretation | None:
        h = ask_hash(ask)
        return next((i for i in self.interpretations if i.hash == h), None)

    def as_dict(self) -> dict:
        d = {"id": self.id, "src": self.src, "created": self.created,
             "interpretations": [i.as_dict() for i in self.interpretations]}
        if self.attempts:                 # omitted when empty — most nodes, forever
            d["attempts"] = list(self.attempts)
        return d

    @staticmethod
    def from_dict(d: dict) -> "Context":
        c = Context(id=d.get("id", ""), src=d.get("src", SRC_PROMPT), created=d.get("created", ""),
                    attempts=[a for a in (d.get("attempts") or []) if isinstance(a, dict)])
        for raw in d.get("interpretations") or []:
            if not isinstance(raw, dict) or not raw.get("ask"):
                continue
            answers, disputed = [], {}
            for a in raw.get("answers") or []:
                if isinstance(a, str):
                    answers.append(a)
                elif isinstance(a, dict) and a.get("engram"):
                    answers.append(a["engram"])
                    if isinstance(a.get("disputed"), dict):
                        disputed[a["engram"]] = a["disputed"]
            c.interpretations.append(Interpretation(
                ask=raw["ask"], hash=raw.get("hash", ""), answers=answers, disputed=disputed,
                # absent on every node written before — reads back as `{}`, never as an error
                proposed={k: v for k, v in (raw.get("proposed") or {}).items() if isinstance(v, dict)},
                at=raw.get("at", ""), tool=raw.get("tool", ""), cmd=raw.get("cmd", ""),
                raw=raw.get("raw", ""), src=raw.get("src", c.src)))
        return c


# ── STORAGE ───────────────────────────────────────────────────────────────────────────────────────

def context_dir(root: Path) -> Path:
    return Path(root) / "context"


def path_for(root: Path, cid: str, src: str = SRC_PROMPT) -> Path:
    return context_dir(root) / src / cid[:SHARD] / f"{cid}.json"


def load_any(root: Path, cid: str) -> "Context | None":
    """A node BY ID, whatever shard it lives in — the by-id door."""
    d = context_dir(root)
    direct = load(root, cid, SRC_PROMPT)
    if direct is not None:
        return direct
    if not d.is_dir():
        return None
    for shard in sorted(x.name for x in d.iterdir() if x.is_dir()):
        if shard == SRC_PROMPT:
            continue                       # already tried, and trying twice is only slower
        got = load(root, cid, shard)
        if got is not None:
            return got
    return None


def load(root: Path, cid: str, src: str = SRC_PROMPT) -> Context | None:
    p = path_for(root, cid, src)
    try:
        return Context.from_dict(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def save(root: Path, ctx: Context) -> Path:
    """Write atomically — temp+rename, so a crash leaves the old file, never a half-written one."""
    from engram.store import guard_live_write
    guard_live_write(root)          # a stray process may not write the live graph
    p = path_for(root, ctx.id, ctx.src)
    p.parent.mkdir(parents=True, exist_ok=True)
    from engram.store import atomic_write
    # the store is owner-only, including this tree — 0600 from the temp file's first byte
    atomic_write(p, json.dumps(ctx.as_dict(), indent=1, ensure_ascii=False), private=True)
    return p


FULL_SCAN_OK: "dict[str, str]" = {
    # ── derived views: the output IS a function of every node ──────────────────────────────────
    "engram/context.py::build_index": "rebuilds index-context.md FROM every node — reading all of them is the definition of a full rebuild",
    "engram/keys.py::context_keys": "derives the keys index's context half across the whole corpus, once per rebuild that cannot use the index ledger",
    "engram/store.py::build_index": "the rebuild walks the corpus ONCE and hands it to keys_index and _contexts_by_engram",
    "engram/store.py::_contexts_by_engram": "inverts node→engrams into engram→nodes; an inversion is total by definition",
    "engram/store.py::_pages_from_ledger": "the ledger's CONTEXT group re-derives the context map and keys from every node — and ONLY when the context store's stamp moved; otherwise the ledger serves them and no node is read",
    "engram/context.py::entry": "ENTRY's fallthrough — the index is DERIVED and disposable, so a cold or half-rebuilt store must still answer from the node files",
    "engram/context.py::remember": "the same fallthrough on the write side: an index that names a node which does not confirm the ask is not trusted",
    # ── offline sweeps and reports: no interactive budget, and they aggregate over everything ──
    "engram/context.py::adjudicate": "settles disputes across the whole corpus on the daemon's cadence",
    "engram/context.py::render_disputes": "a GENERATED report over every node — a partial report would be a lie",
    "engram/context.py::expire_verdicts": "an age sweep; every node is a candidate by definition",
    "engram/context.py::stamp_attempt": "records an attempt against whichever node holds it, on the write path of a daemon sweep",
    "engram/context.py::remember_failure": "the failure writer's fallthrough, mirroring remember()",
    "engram/daemon.py::seal_changed": "the sealing sweep asks which nodes changed — all of them are candidates",
    "engram/lanes.py::_prioritised": "orders the work queue over every pending subject, on the daemon",
    "engram/cli.py::_contexts_learned": "a session STAT: counts interpretations created since session-open, an aggregate over every node",
    # ── miners: offline proposal passes, budgeted by the work lane ─────────────────────────────
    "engram/miners.py::dangling_edges": "the read-only audit view of broken edges across the corpus",
    "engram/miners.py::reconcile_deletions": "repairs edges pointing at deleted pages; every node is a candidate",
    "engram/miners.py::repair_failed_ask": "searches the corpus for an answer a failed ask never got",
    "engram/miners.py::fill_gap": "the gap pass runs over everything the corpus does NOT answer",
    "engram/miners.py::propose_links": "link proposals are pairwise over the corpus",
    "engram/miners.py::adjudicate_dispute": "a dispute is settled against all evidence, not a sample",
    "engram/patterns/miners.py::mine_path": "pattern mining over the whole corpus, on the work lane",
    "engram/patterns/miners.py::mine_negative": "negative-pattern mining, same pass",
    "engram/patterns/miners.py::revoke_negatives": "revocation re-examines every mined negative",
}


def all_contexts(root: Path) -> list[Context]:
    """Every context node. The derived views (`index-<ns>-keys.md`) are rebuilt from this."""
    out: list[Context] = []
    d = context_dir(root)
    if not d.exists():
        return out
    for f in sorted(d.rglob("*.json")):
        try:
            out.append(Context.from_dict(json.loads(f.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue                        # a corrupt node must not blind the whole layer
    return out


def _rows_for(ctx: "Context") -> list[str]:
    """One node's index rows. The ONE place a row is shaped — `build_index` uses it too, so the full
    rebuild and the incremental update cannot drift into two formats.
    """
    from engram.keys import keys_for

    return [_ROW.format(ask_hash=i.hash, node_id=ctx.id, src=ctx.src,
                        answers=",".join(i.answers),
                        keys=" ".join(sorted(keys_for(i.ask))))
            for i in ctx.interpretations]


def update_index_for(root: Path, ctx: "Context") -> None:
    """Refresh ONE node's rows in `index-context.md`, without reading the other nodes."""
    path = index_path(root)
    try:
        old = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        _refresh_index(root)                      # no index yet — build the whole thing, once
        return
    header = old[0] if old and old[0].startswith("#") else ""
    kept = [ln for ln in old[1:] if ln and not ln.startswith("#")
            and (ln.split("\t")[1] if "\t" in ln else None) != ctx.id]
    rows = kept + _rows_for(ctx)
    try:
        from engram.store import atomic_write
        atomic_write(path, (header + "\n" if header else "") + "\n".join(rows) + ("\n" if rows else ""))
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("context", "updating one node's index rows (falling back to a full rebuild)", exc)
        _refresh_index(root)


def _index_lookup(root: Path, ask_hash: str, engrams: list[str]) -> "tuple[str | None, str | None]":
    """`(exact_node_id, target_node_id)` from `index-context.md` — WITHOUT reading a single node."""
    wanted = set(engrams)
    exact = target = None
    try:
        text = index_path(root).read_text(encoding="utf-8")
    except OSError:
        return (None, None)
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        row_hash, node_id, _src, answers = parts[0], parts[1], parts[2], parts[3]
        if row_hash == ask_hash:
            exact = node_id                      # the interpretation itself is already stored
            break                                # an exact hit ends it — nothing else can matter
        if target is None and wanted.intersection(answers.split(",") if answers else ()):
            target = node_id                     # a node that already answers with one of these
    return (exact, target)


# ── THE WRITE RULE (Q1 R1) — deterministic, no similarity threshold ───────────────────────────────

#: WHERE a session's active question is pinned. Derived state, safe to delete: losing it costs one
#: session's Read-matching until its next ask, never a wrong answer.
ACTIVE_DIR = "active"


def _active_path(root: Path, session_id: str) -> Path:
    from engram import naming
    sid = naming.slug(session_id or "", fallback="")
    return context_dir(root) / ACTIVE_DIR / f"{sid}.json"


def set_active(root: Path, session_id: str, node_id: str) -> bool:
    """Pin the question THIS session is working on. Returns whether it landed."""
    if not (session_id or "").strip() or not (node_id or "").strip():
        return False
    try:
        path = _active_path(root, session_id)
        if path.name == ".json":
            return False
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps({"node": node_id,
                                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}),
                        encoding="utf-8")
        return True
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("context", f"pinning the active question for {session_id[:8]}", exc,
                        advisory=True)
        return False


def active_ask(root: Path, session_id: str) -> str:
    """The QUESTION this session is working on, or `""` when it has not asked one yet."""
    if not (session_id or "").strip():
        return ""
    try:
        path = _active_path(root, session_id)
        if not path.exists():
            return ""
        node_id = (json.loads(path.read_text(encoding="utf-8")) or {}).get("node", "")
    except (OSError, ValueError):
        return ""
    if not node_id:
        return ""
    node = load_any(root, node_id)          # by-id door, never a corpus walk
    if node is None or not node.interpretations:
        return ""
    return node.interpretations[-1].ask or ""


def remember(root: Path, ask: str, engrams: list[str], *, src: str = SRC_PROMPT,
             tool: str = "", cmd: str = "", raw: str = "", scrub=None) -> str | None:
    """Record that `ask` was answered by `engrams`. Returns the context id, or None if nothing stored."""
    if scrub is None:
        from engram.authoring import _scrub_context as scrub
    _full = (scrub(ask) or "")
    ask = _full[:ASK_MAX]
    if not ask or not engrams:
        return None
    from engram import naming as _naming
    if not _naming.is_meaningful_ask(ask):
        return None

    if not raw and _full != ask:
        raw = _full

    from engram import naming
    if naming.slug(ask) in {naming.slug(e) for e in engrams}:
        return None
    cmd, raw = (scrub(cmd) or "") if cmd else "", (scrub(raw) or "") if raw else ""
    engrams = list(dict.fromkeys(engrams))
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    _exact, _target = _index_lookup(root, ask_hash(ask), engrams)
    if _exact is not None:
        _c = load(root, _exact, src) or load_any(root, _exact)
        if _c is not None and (_existing := _c.find(ask)) is not None:
            if (new_answers := [e for e in engrams if e not in _existing.answers]):
                _existing.answers.extend(new_answers)
                save(root, _c)
                update_index_for(root, _c)
            return _c.id
        # The index named a node that does not confirm the ask — a stale or hand-edited index. Fall
        # through to the scan rather than trust it: this is the disposable view, not the fact.
    elif _target is not None:
        _c = load(root, _target, src) or load_any(root, _target)
        if _c is not None:
            interp = Interpretation(ask=ask, answers=engrams, at=now, tool=tool, cmd=cmd, raw=raw, src=src)
            _c.interpretations.append(interp)
            save(root, _c)
            update_index_for(root, _c)
            return _c.id
    elif index_path(root).exists():
        # 🔑 A COMPLETE index that named nothing IS an answer: no node holds this ask and none answers
        # with these engrams, so the scan can only agree. Creating the node here is what turns the
        # common case — a question never asked before — from 2,072 file reads into zero.
        target_new = Context(id=ask_hash(ask), src=src, created=now)
        target_new.interpretations.append(
            Interpretation(ask=ask, answers=engrams, at=now, tool=tool, cmd=cmd, raw=raw, src=src))
        save(root, target_new)
        update_index_for(root, target_new)
        return target_new.id

    target: Context | None = None
    for c in all_contexts(root):
        if (existing := c.find(ask)) is not None:
            if (new := [e for e in engrams if e not in existing.answers]):
                existing.answers.extend(new)
                save(root, c)
            return c.id
        if any(set(i.answers) & set(engrams) for i in c.interpretations):
            target = target or c            # a node already answers with one of these engrams

    interp = Interpretation(ask=ask, answers=engrams, at=now, tool=tool, cmd=cmd, raw=raw, src=src)
    if target is None:
        target = Context(id=ask_hash(ask), src=src, created=now)
    target.interpretations.append(interp)
    save(root, target)
    update_index_for(root, target)   # ONE node changed; falls back to a full build if
                                     # there is no index yet, so the cold path stays correct
    return target.id


#: The no-LLM failsafe report (Q1 R4). A GENERATED file, rewritten from the nodes every cycle and
#: never hand-edited — so it cannot drift from the state it describes. **State lives in one place;
#: reports are generated from it.**
DISPUTES_REPORT = "context_disputes.txt"


def adjudicate(root: Path, offered: dict[tuple[str, str], int], used: set[str],
               threshold: int) -> int:
    """Record a dispute on every link OFFERED >= `threshold` times and never USED. Returns how many."""
    marked = 0
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for c in all_contexts(root):
        changed = False
        for i in c.interpretations:
            for engram in i.answers:
                key = (i.hash, engram)
                count = offered.get(key, 0)
                mark = i.disputed.get(engram)
                if engram in used:
                    continue
                if mark is not None:
                    # 🔑 a DENIAL stands until NEW evidence: `offered` is cumulative and never resets, so
                    # re-marking on the total re-judged a good link every tick (one edge 316 times in 20 days). Only
                    # as many unused offers SINCE the denial as raised the first suspicion re-open it.
                    if mark.get("verdict") != "denied" or count - int(mark.get("count") or 0) < threshold:
                        continue
                elif count < threshold:
                    continue
                i.disputed[engram] = {"count": count, "since": now,
                                      "why": f"offered {count}x, never used"}
                changed = True
                marked += 1
                try:
                    from engram import queue as _queue
                    _queue.enqueue(_queue.DISPUTE, {"kind": "context", "id": c.id},
                                   problem=f"is `{engram}` a wrong answer for: {i.ask}",
                                   before_context=f"offered {count}x through this interpretation, never used")
                except Exception as exc:
                    from engram import logs as _logs
                    _logs.swallowed("context", "queueing a dispute for adjudication", exc)
        if changed:
            save(root, c)
    if marked:
        _refresh_index(root)
    return marked


#: a denial's verdict value: a settled link, kept on the edge so a cumulative offer count cannot re-open it.
DENIED = "denied"


def deny(interp: "Interpretation", engram: str, by: str) -> None:
    """Record that `engram` IS a right answer for `interp` — the ONE shape a denial takes, whoever renders
    it. `count` stays the offers that raised the suspicion, the evidence the denial answered:
    `adjudicate` re-opens the edge only when as many new unused offers arrive again.
    """
    mark = interp.disputed.get(engram) or {}
    interp.disputed[engram] = {"verdict": DENIED, "by": by,
                               "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                               "count": int(mark.get("count") or 0)}


def render_disputes(root: Path) -> int:
    """Write `context_disputes.txt` from the nodes. Returns the number of disputed links reported."""
    lines: list[str] = []
    for c in sorted(all_contexts(root), key=lambda x: x.id):
        for i in c.interpretations:
            for engram, d in sorted(i.disputed.items()):
                if d.get("verdict") == DENIED:
                    continue
                verdict = d.get("verdict", "")
                lines.append(f"{c.id}\t{i.hash}\t[[{engram}]]\t{d.get('count', 0)}\t"
                             f"{d.get('since', '')}\t{d.get('why', '')}\n"
                             f"    ask: {i.ask}\n"
                             f"    {VERDICT_MARK} {verdict}")
    p = Path(root) / DISPUTES_REPORT
    # ⚠️ The old header said "Do not hand-edit", which D3 reverses: this file is now the
    # EDIT SURFACE for a human or an agent. It is still GENERATED — the node stays the source of
    # truth — so edits are applied back with `engram judge --apply`, not read from here at runtime.
    header = ("# DISPUTED context links — a dispute is a SUSPICION, not a verdict.\n"
              "# The link was offered repeatedly and never used. NOTHING has been deleted: a wrong\n"
              "# deletion is invisible, so a confirmed dispute only loses PRECEDENCE, never existence.\n"
              "#\n"
              "# TO JUDGE: write `confirmed` or `denied` after `verdict:` on any row, then run\n"
              "#     engram judge --apply <this file>\n"
              "# or judge one edge directly:\n"
              "#     engram judge <node> <engram> confirmed|denied\n"
              "# Using the page also clears its suspicion. No verdict is permanent — they expire.\n"
              "#\n"
              "# This file is REGENERATED each cycle from the nodes; rows are keyed by (node, engram),\n"
              "# so your edited copy still applies even if it was rewritten while you were reading.\n"
              f"# node\tinterpretation\tengram\tcount\tsince\twhy\n")
    p.write_text(header + ("\n".join(lines) + "\n" if lines else "# (none)\n"), encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    return len(lines)


_NOT_AN_ASK = (
    "<cross-session-message",   # one Claude session messaging another (uds: socket envelope)
)


def is_a_human_ask(text: str) -> bool:
    """Did a person ASK this? A machine envelope is not a knowledge gap."""
    return not (text or "").lstrip().startswith(_NOT_AN_ASK)


def remember_failure(root: Path, ask: str, *, src: str = SRC_FAILURE, scrub=None) -> str | None:
    """Record a FAILED ask — a context node whose interpretation has an **EMPTY `answers` list**. Q3"""
    if not is_a_human_ask(ask):
        return None                        # the harness typed it, not a person
    # the other door: a failed ask that is MARKUP is a live question nobody
    # asked, and it enters the same graph with an empty `answers` list.
    from engram import naming as _naming
    if not _naming.is_meaningful_ask(ask):
        return None
    if scrub is None:
        from engram.authoring import _scrub_context as scrub
    full = (scrub(ask) or "")
    text = full[:ASK_MAX]
    if not text:
        return None

    for c in all_contexts(root):
        if (existing := c.find(text)) is not None:
            return c.id                 # dedup by ask-hash: a repeat is the SAME question, not a new one
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    node = Context(id=ask_hash(text), src=src, created=now)
    node.interpretations.append(Interpretation(
        ask=text, answers=[], at=now, raw=(full if full != text else ""), src=src))
    save(root, node)
    _refresh_index(root)
    return node.id


def stamp_attempt(root: Path, node_id: str, by: str, result: str, at: str = "") -> bool:
    """Record on the durable node that work was attempted — Q6 's *"delete the bulk, keep a stamp"*."""
    for c in all_contexts(root):
        if c.id != node_id:
            continue
        c.attempts.append({"at": at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "by": by, "result": result})
        save(root, c)
        return True
    return False


def _refresh_index(root: Path) -> None:
    """Keep derived index in step with the nodes. Never raises — it is a cache, not a fact."""
    try:
        build_index(root)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("context", "refreshing the derived context index", exc)


MATCH_ORDER: dict[str, tuple[str, ...]] = {
    "UserPromptSubmit":            ("ask",),
    "SessionStart":                ("ask",),
    "PreToolUse[Bash]":            ("cmd", "ask"),
    "PreToolUse[Edit|Write]":      ("ask",),
}


def match_fields(checkpoint: str) -> tuple[str, ...]:
    """The fields this checkpoint may compare against. Unknown checkpoints fall back to prose."""
    return MATCH_ORDER.get(checkpoint, ("ask",))


def score(ctx: Context, query_tokens: set[str]) -> tuple[float, Interpretation | None]:
    """`(score, the interpretation that produced it)` — **MAX over interpretations, never an aggregate.**"""
    from engram.keys import keys_for, phrase_strength
    best, who = 0.0, None
    for i in ctx.interpretations:
        s = phrase_strength(query_tokens, [keys_for(i.ask)])
        if s > best:
            best, who = s, i
    return best, who


INDEX_NAME = "index-context.md"

#: One row per INTERPRETATION, tab-separated: the unit that matches is the interpretation, never the
#: node (*"matching happens per INTERPRETATION, never per node"*), so the index is keyed the
#: way it is read.
_ROW = "{ask_hash}\t{node_id}\t{src}\t{answers}\t{keys}"


def index_path(root: Path) -> Path:
    return Path(root) / INDEX_NAME


def build_index(root: Path) -> int:
    """Rebuild `index-context.md` from the nodes. Returns the number of interpretations indexed."""
    rows: list[str] = []
    for c in all_contexts(root):
        rows.extend(_rows_for(c))      # ONE row shape, shared with `update_index_for`
    text = "# Engram index — contexts (DERIVED, disposable; ask-hash -> node/interpretation)\n"
    text += "\n".join(rows) + ("\n" if rows else "")
    p = index_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    from engram.store import atomic_write
    atomic_write(p, text, private=True)              # owner-only from the first byte, never chmodded after
    return len(rows)


def _read_index(root: Path) -> list[tuple[str, str, str, list[str], set[str]]]:
    """`[(ask_hash, node_id, src, answers, keys)]`, or when there is no index yet."""
    p = index_path(root)
    if not p.exists():
        return []
    out = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 5:
                continue
            out.append((parts[0], parts[1], parts[2],
                        [a for a in parts[3].split(",") if a], set(parts[4].split())))
    except OSError:
        return []
    return out


def siblings(root: Path, name: str, limit: int = 5) -> list[tuple[str, int]]:
    """`(page, strength)` for pages that ANSWERED THE SAME QUESTION as `name`, strongest first."""
    if not name:
        return []
    from collections import defaultdict
    seen: "defaultdict[str, set[str]]" = defaultdict(set)
    for ask_hash, _node_id, _src, answers, _keys in _read_index(root):
        if name not in answers:
            continue
        for other in answers:
            if other and other != name:          # a page is not its own sibling
                seen[other].add(ask_hash)
    ranked = sorted(((n, len(h)) for n, h in seen.items()), key=lambda x: (-x[1], x[0]))
    return ranked[:limit]


def find_by_ask_hash(root: Path, ask: str) -> tuple[str, str] | None:
    """`(node_id, src)` for an EXACT repeat of `ask`, via the derived index — O(1) fast path."""
    h = ask_hash(ask)
    for row_hash, node_id, src, _answers, _keys in _read_index(root):
        if row_hash == h:
            return node_id, src
    return None


def entry(root: Path, ask: str, checkpoint: str = "UserPromptSubmit") -> tuple[float, Interpretation | None]:
    """**THE CONTEXT LAYER'S FRONT DOOR**."""
    from engram.keys import keys_for, phrase_evidence, phrase_strength
    if "ask" not in match_fields(checkpoint):
        return 0.0, None
    q = keys_for(ask or "")
    if not q:
        return 0.0, None

    rows = _read_index(root)
    if rows:
        best_hash, best_node, best_src, best = "", "", "", 0.0
        for row_hash, node_id, src, _answers, keys in rows:
            if not keys:
                continue
            s = phrase_strength(q, [keys])
            if s > best and phrase_evidence(q, [keys]):
                best_hash, best_node, best_src, best = row_hash, node_id, src, s
        if not best_hash:
            return 0.0, None
        node = load(root, best_node, best_src)
        if node is not None:
            who = next((i for i in node.interpretations if i.hash == best_hash), None)
            if who is not None:
                return best, who
        # the index named a node that is gone or has moved on — fall through and re-derive honestly

    best, who = 0.0, None
    for c in all_contexts(root):
        s, i = score(c, q)
        # EVIDENCE gates, strength ranks — the same split `keys.py` draws, for the same reason: one
        # shared word has a real, tiny strength and must not open a gate.
        if i is None or s <= best or not phrase_evidence(q, [keys_for(i.ask)]):
            continue
        best, who = s, i
    return best, who


# ── SUSPICION — the realtime signal, DERIVED, that bridges detection and the verdict ─────────────

def suspicion(offered: dict[tuple[str, str], int], used: set[str],
              interp_hash: str, engram: str, threshold: int) -> float:
    """How suspect is this edge RIGHT NOW? `0.0` = clean, `1.0` = at the dispute threshold."""
    if engram in used or threshold <= 0:
        return 0.0
    return min(1.0, offered.get((interp_hash, engram), 0) / float(threshold))


def rank_answers(interp, offered: dict[tuple[str, str], int], used: set[str],
                 threshold: int) -> list[str]:
    """`interp.answers`, LEAST-SUSPECT FIRST — the ordering the advisor should walk."""
    scored = [(suspicion(offered, used, interp.hash, e, threshold),
               1.0 if e in (interp.disputed or {}) and (interp.disputed[e].get("verdict") != DENIED) else 0.0, n, e)
              for n, e in enumerate(interp.answers)]
    scored.sort(key=lambda r: (r[1], r[0], r[2]))
    return [e for *_x, e in scored]


def expire_verdicts(root: Path, ttl_days: int) -> int:
    """Drop verdicts older than `ttl_days`, returning the edge to normal standing."""
    if ttl_days <= 0:
        return 0
    cutoff = time.time() - ttl_days * 86400
    cleared = 0
    for c in all_contexts(root):
        changed = False
        for i in c.interpretations:
            for engram, mark in list((i.disputed or {}).items()):
                if not mark.get("verdict"):
                    continue                      # an unjudged suspicion never expires — it is live
                if mark.get("verdict") == DENIED:
                    continue                      # re-opened by NEW evidence, never by age (no time limit)
                try:
                    since = time.mktime(time.strptime(mark.get("since", ""), "%Y-%m-%dT%H:%M:%SZ"))
                except (ValueError, TypeError):
                    continue                      # unparseable: leave it rather than guess
                if since < cutoff:
                    i.disputed.pop(engram, None)
                    changed = True
                    cleared += 1
        if changed:
            save(root, c)
    if cleared:
        _refresh_index(root)
    return cleared


#: The marker a human or agent writes into the rendered report. Parsed back by `apply_verdicts`.
VERDICT_MARK = "verdict:"


def judge(root: Path, node_id: str, engram: str, verdict: str, why: str = "",
          by: str = "human") -> bool:
    """Record a human's or agent's verdict on ONE edge. Returns whether anything changed."""
    if by not in ("human", "agent"):
        raise ValueError(f"by must be 'human' or 'agent', got {by!r}")
    v = (verdict or "").strip().lower()
    if v not in ("confirmed", "denied"):
        raise ValueError(f"verdict must be 'confirmed' or 'denied', got {verdict!r}")
    node = load_any(root, node_id)          # by-id door, never a corpus walk
    if node is None:
        return False
    changed = False
    for i in node.interpretations:
        if engram not in (i.disputed or {}):
            continue
        if v == "denied":
            deny(i, engram, by)                   # RECORDED — popping it had it re-judged every tick
        else:
            i.disputed[engram]["verdict"] = "confirmed"
            i.disputed[engram]["by"] = by
            if why:
                i.disputed[engram]["why_confirmed"] = why
        changed = True
    if changed:
        save(root, node)
        _refresh_index(root)
    return changed


def apply_verdicts(root: Path, report: Path, by: str = "human") -> dict:
    """Parse an EDITED disputes report and apply every verdict in it."""
    out = {"applied": 0, "skipped": 0}
    try:
        lines = Path(report).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    current: tuple[str, str] | None = None
    for line in lines:
        if line.lstrip().startswith("#"):
            continue
        ids = re.findall(r"\b([0-9a-f]{16})\b", line)
        names = re.findall(r"\[\[([^\]]+)\]\]", line)
        if ids and names:
            current = (ids[0], names[0])
            continue
        if VERDICT_MARK not in line:
            continue
        v = line.partition(VERDICT_MARK)[2].strip().split()[0].lower() \
            if line.partition(VERDICT_MARK)[2].strip() else ""
        if not current or v not in ("confirmed", "denied"):
            out["skipped"] += 1
            continue
        try:
            if judge(root, current[0], current[1], v, by=by):
                out["applied"] += 1
            else:
                out["skipped"] += 1
        except ValueError:
            out["skipped"] += 1
    return out
