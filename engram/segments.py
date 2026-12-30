"""STAGE 0 + STAGE 1 of the staged frame producer — SEGMENT and SIGNATURE, both FREE."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

# imported at module scope because `DRAFT_PROMPT` is a module constant.
# Safe: `frames` imports THIS module lazily, inside `build`, so there is no cycle.
from engram import frames as _frames_rule
from engram import schema as _schema

#: ~~`_TOOL` / `_TOOL_NAME` — tool-call MARKERS in the body~~ DELETED: the page format made a tool
#: call its own ROLE, the markers matched nothing, and `tools` read 0 on every row; `signature` counts the role.
#: A path-shaped token. Deliberately loose: `files` is a diagnostic hint, not a manifest.
_FILE = re.compile(r"[\w./-]+\.(?:py|md|toml|json|sh|yaml|yml|txt|jsonl)\b")
#: Failure markers, in the words they actually appear in.
_ERROR = re.compile(r"\b(?:Traceback|Error|FAILED|assert|Exception|exit code [1-9]|refus\w+)\b", re.I)

CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class Segment:
    """One subarc: a user instruction and everything that followed it, as INDICES into `turns`."""

    start: int
    end: int                       # exclusive
    turns: list = field(default_factory=list)


MAX_SEGMENT_TURNS = 1000


def segment(turns: list[tuple[str, str]], machine=None) -> list[Segment]:
    """STAGE 0 — split at USER turns. Deterministic, no model, no content read."""
    starts = [i for i, (role, text) in enumerate(turns) if role == "user" and not (machine and machine(text))]
    if not starts:
        bounds = [(0, len(turns))] if turns else []
    else:
        bounds = [(s, starts[n + 1] if n + 1 < len(starts) else len(turns)) for n, s in enumerate(starts)]
    # a segment is at most `MAX_SEGMENT_TURNS`; a longer one is SPLIT into consecutive pieces, never dropped.
    return [Segment(a, min(a + MAX_SEGMENT_TURNS, e), turns[a:min(a + MAX_SEGMENT_TURNS, e)])
            for s, e in bounds for a in range(s, e, MAX_SEGMENT_TURNS)]


def signature(turns: list[tuple[str, str]], seg: Segment) -> dict:
    """STAGE 1 — what a segment IS, computed in code: the diagnostic row `engram signature` prints."""
    rows = turns[seg.start:seg.end]
    ask = next((t for r, t in rows if r == "user"), "").strip()
    prose = sum(len(t) for r, t in rows if r in ("user", "assistant"))
    body = "\n".join(t for _, t in rows)
    # BASENAMES, not paths: a reader needs the file's IDENTITY, not the directory chain.
    files = sorted({f.rsplit("/", 1)[-1] for f in _FILE.findall(body)})[:5]
    return {"start": seg.start, "end": seg.end, "turns": len(rows), "ask": " ".join(ask.split())[:120],
            "asst_bytes": sum(len(t) for r, t in rows if r == "assistant"),
            "prose_bytes": prose, "tools": sum(1 for r, _t in rows if r == "tool"),
            "files": files, "errors": len(_ERROR.findall(body))}


PROSE_FLOOR_CHARS = 200


def candidates(turns: list[tuple[str, str]], machine=None, floor: int = PROSE_FLOOR_CHARS) -> list[Segment]:
    """Every segment, as `segment` bounds them, in which the assistant wrote at least `floor` chars."""
    return [s for s in segment(turns, machine)
            if sum(len(t) for r, t in turns[s.start:s.end] if r == "assistant") >= floor]


def segment_key(turns: list[tuple[str, str]], seg: Segment) -> str:
    """A segment's identity that survives a re-render or a join: its opening user text plus its first 200
    assistant chars, hashed. Turn INDICES do not survive.
    """
    import hashlib
    rows = turns[seg.start:seg.end]
    user = next((t for r, t in rows if r == "user"), "")
    asst = next((t for r, t in rows if r == "assistant"), "")[:200]
    return hashlib.sha256(f"{user}\x1f{asst}".encode()).hexdigest()[:16]


def signature_table(turns: list[tuple[str, str]], machine=None, floor: int = PROSE_FLOOR_CHARS) -> list[dict]:
    """The session's CANDIDATES as one table of signatures — what `engram signature` prints."""
    return [signature(turns, s) for s in candidates(turns, machine, floor)]


def render(table: list[dict]) -> str:
    """The candidate table, one line per segment, no bodies — `engram signature`'s view."""
    return "\n".join(
        f"[{r['start']}] {r['turns']}t {r['prose_bytes']}b tools={r['tools']}"
        f"{' err=' + str(r['errors']) if r['errors'] else ''}"
        f"{' files=' + ','.join(r['files']) if r['files'] else ''} :: {r['ask']}"
        for r in table)


def token_estimate(table: list[dict]) -> int:
    """The signature table's size in tokens, as `engram signature` prints it. The number that must scale
    with the segment count, not with bytes.
    """
    return len(render(table)) // CHARS_PER_TOKEN


# ── STAGE 3 · WRITE — every candidate, PROSE only ──────────────────────────────────

def prose(turns: list[tuple[str, str]], seg: Segment, cap: int | None = "default") -> str:
    """The writable material of a segment: user + assistant turns, nothing else."""
    text = "\n\n".join(f"{role}: {text}" for role, text in turns[seg.start:seg.end]
                        if role in ("user", "assistant"))
    return _cap(text, PROSE_CAP_CHARS if cap == "default" else cap)


def _slot_hint(help_text: str) -> str:
    """The first clause of a slot's `schema` help — its MEANING, bounded."""
    first = re.split(r"(?<=[.;—])\s|\s—\s", (help_text or "").strip())[0]
    if len(first) > 90:
        first = first[:90].rsplit(" ", 1)[0]      # a word boundary — never "sessio"
    return first.rstrip(" .;—,")


def _slot_table() -> str:
    """Each distillable kind, its REQUIRED slots, and what each slot MEANS — all from `schema`. Names alone
    let a `deferred`'s `question` be filled with a chat line; +942 chars/call.
    """
    return "".join(
        f"  {k} -> " + "; ".join(f"{s.name} ({_slot_hint(s.help)})" if _slot_hint(s.help) else s.name
                                  for s in _schema.TYPES[k].slots if s.required) + "\n"
        for k in _schema.distillable())


#: 🔒 The kind list and slot table are DERIVED from `schema.distillable()`. Hand-typed,
#: they offered the retired `frame` and never `deferred`/`memory`: 230 of 794 frames kept an engram.
DRAFT_PROMPT = (
    "Below is the PROSE of one segment of a coding session — what was said, with tool output "
    "removed.\n\nWrite these lines and nothing else:\n"
    f"problem: <what was being solved, one sentence. {_frames_rule.CONCRETE_REQUIREMENT}>\n"
    "outcome: <what was settled or learned, one sentence>\n"
    "ruled_out: <what was TRIED and RULED OUT in this segment — each dead end, `;;`-separated — or NONE. "
    "Only what the prose shows was tried; never invent one.>\n"
    f"kind: <{'|'.join(_schema.distillable())}, or `none`>\n"
    "slots: <slot>=<text> ;; <slot>=<text> ;; ...\n"
    "ask: <the question a future session would ASK to reach this — write it yourself, or NONE>\n\n"
    "🚨 `kind: none` is the RIGHT answer whenever this segment does not genuinely carry that kind's "
    "slots. A wrong kind with invented slots is worse than no page at all — it is OFFERED to someone "
    "mid-task, and an invented `fix:` is read by someone mid-incident. An untyped block is DISCARDED, "
    "never filed as a generic fact: a page the advisor can never offer costs tokens and helps nobody.\n"
    "The slots each kind requires:\n"
    + _slot_table() +
    "\n"
    "🚨 If real work was attempted and did NOT close, say so literally:\n"
    "outcome: unresolved: <why it is still open>\n"
    "An open arc is REAL and must not be dressed as a closure — forcing it to look resolved is a "
    "fabrication, and `unresolved:` is the exact marker a cross-session thread is grown from. "
    "Reply NONE only when the segment attempted nothing worth returning to.\n\n")


def draft(turns: list[tuple[str, str]], seg: Segment, llm_fn) -> dict | None:
    """STAGE 3 — a frame's two slots, written from PROSE ONLY. One model call per selected segment."""
    text = prose(turns, seg)
    if not text.strip():
        return None
    return _parse_reply((llm_fn(DRAFT_PROMPT + text, "draft") or "").strip(), seg)


def why_nothing(reply: "str | None") -> str:
    """Why `_parse_reply` made no frame of this reply: a key of `frames.ATTEMPT_CAUSES`. `None` is a draft
    that made no call because its segment held no prose.
    """
    if reply is None:
        return "no-turns"
    text = reply.strip()
    if not text:
        return "empty-reply"
    return "model-said-none" if text.upper().startswith("NONE") else "unreadable-reply"


def _parse_reply(reply: str, seg: Segment) -> dict | None:
    """The ONE reader of the draft reply format. `draft` and `refine` share it, so the two cannot drift on
    what a line means.
    """
    if not reply or reply.upper().startswith("NONE"):
        return None
    # 🔑 ONE pass now yields the frame AND its typed engram AND its recall ask. The draft and
    # the judge used to read the SAME selected prose in two calls, and the judge is where `kind:` went
    # missing — asking for the type here means the model names it while the prose is still in context.
    got: dict = {}
    slots: dict = {}
    for line in reply.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip().lower().lstrip("-* "), v.strip()
        if k == "ruled_out":
            # the dead ends, so a THREAD's path can be grounded rather than invented.
            got["ruled_out"] = [] if v.upper().startswith("NONE") else \
                [x.strip() for x in v.split(";;") if x.strip() and x.strip().upper() != "NONE"]
        elif k in ("problem", "outcome", "kind"):
            got[k] = v
        elif k == "ask":
            got["ask"] = "" if v.upper().startswith("NONE") else v
        elif k == "slots":
            for part in v.split(";;"):
                sk, _, sv = part.partition("=")
                if sk.strip() and sv.strip():
                    slots[sk.strip().lower()] = sv.strip()
    if not (got.get("problem") and got.get("outcome")):
        return None
    kind = (got.get("kind") or "").strip().lower()
    return {"start": seg.start, "end": seg.end, "problem": got["problem"], "outcome": got["outcome"],
            "ask": got.get("ask", ""), "ruled_out": got.get("ruled_out", []),
            # `none`, empty or unparseable all mean NO ENGRAM — never a generic `fact`.
            "kind": "" if kind in ("", "none", "n/a") else kind,
            "slots": slots}


#: the prompt that CHECKS a skeleton the session wrote while it held the context. Its line spec is
#: the tail of `DRAFT_PROMPT`, reused verbatim, so `_parse_reply` reads both replies.
REFINE_PROMPT = (
    "Below is a SKELETON of one piece of work, written by the coding session WHILE it was happening, and the "
    "prose of that segment (its start and its end). The skeleton is a claim, not proof: keep what the prose "
    "supports and correct what it contradicts. If the prose shows the work did not close, the outcome is "
    "`unresolved: <why>` whatever the skeleton says.\n\n"
    + DRAFT_PROMPT[DRAFT_PROMPT.index("Write these lines"):])


def refine(turns: list[tuple[str, str]], seg: Segment, skeleton: dict, llm_fn, *,
           cap: int = 2000) -> dict | None:
    """One call over the skeleton plus `cap` chars of prose (head + tail), not the full prose."""
    lines = [f"problem: {skeleton.get('problem') or '(not stated)'}",
             f"outcome: {skeleton.get('outcome') or '(not stated)'}",
             f"ruled_out: {' ;; '.join(skeleton.get('ruled_out') or []) or 'NONE'}"]
    text = prose(turns, seg, cap=cap)
    reply = (llm_fn(REFINE_PROMPT + "SKELETON:\n" + "\n".join(lines)
                    + "\n\nPROSE:\n" + text, "draft") or "").strip()
    return _parse_reply(reply, seg)


def skeleton_of(markers: list[dict], seg: Segment) -> dict:
    """What the session marked inside `seg`: problem/outcome/ruled_out from its declared completions, and
    the engrams it saved there.
    """
    ms = [m for m in markers if seg.start <= m["turn"] < seg.end]
    done = [m for m in ms if m["kind"] == "done"]
    ruled: list[str] = []
    for d in done:
        ruled += [r for r in d.get("ruled_out", []) if r not in ruled]
    return {"problem": next((d["problem"] for d in done if d.get("problem")), ""),
            "outcome": done[-1]["note"] if done else "",
            "ruled_out": ruled,
            "engrams": [m["engram"] for m in ms if m["kind"] == "save"]}


# ── THE ENVELOPE — what makes stage 3 bounded rather than lucky ───────────────────────────

PROSE_CAP_CHARS = 8_000

#: What one drafted frame costs to come back. Small by construction — the reply is two lines.
_REPLY_TOKENS = 60


def _cap(text: str, cap: int | None) -> str:
    """Head + tail, with the elision marked so a reader (or a model) knows material was removed."""
    if cap is None or len(text) <= cap:
        return text
    half = cap // 2
    return f"{text[:half]}\n\n[... {len(text) - cap:,} characters elided ...]\n\n{text[-half:]}"


def run(turns: list[tuple[str, str]], llm_fn, *, max_frames: int = 25, machine=None,
        budget: int | None = None, judged=frozenset(),
        floor: int = PROSE_FLOOR_CHARS, markers: list[dict] | None = None, refine_cap: int = 2000,
        hold_back_last: bool = False, deadline: float | None = None) -> dict:
    """Draft every CANDIDATE, heaviest first, until the budget."""
    from engram import llm as _llm
    _before = _llm.TOKENS_TOTAL
    spent = {"tokens_in": 0, "calls": 0}
    _last = {"empty": False}

    def counted(prompt: str, op: str = "") -> str:
        # ⚠️ FORWARD THE OP — an intermediary that narrows an interface undoes the caller's intent.
        spent["tokens_in"] += len(prompt) // CHARS_PER_TOKEN + _REPLY_TOKENS
        spent["calls"] += 1
        reply = llm_fn(prompt, op)
        # `""` is the model client's FAILURE value; a reply the model wrote, even `NONE`, is not.
        _last["empty"] = not (reply or "").strip()
        _last["reply"] = reply
        return reply

    cands = [s for s in candidates(turns, machine, floor) if segment_key(turns, s) not in judged]
    if hold_back_last:
        # at a CHECKPOINT the segment holding the session's last turn is work still in flight: not drafted,
        # not recorded as judged, so the next checkpoint or `session-end` judges it whole. A segment judged mid-work
        # keeps its verdict, because its key does not change as it grows.
        cands = [s for s in cands if s.end < len(turns)]
    asst = {s.start: sum(len(t) for r, t in turns[s.start:s.end] if r == "assistant") for s in cands}
    tools = {s.start: sum(1 for r, _t in turns[s.start:s.end] if r == "tool") for s in cands}
    ta, tt = sum(asst.values()) or 1, sum(tools.values())
    cands.sort(key=lambda s: (-(asst[s.start] / ta + (tools[s.start] / tt if tt else 0.0)), s.start))
    out: list[dict] = []
    done: list[str] = []
    failed = 0
    nothing: dict[str, int] = {}                # why each candidate that made no frame made none
    deadline_stop = False
    for s in cands:
        if len(out) >= max_frames:
            break
        if deadline is not None and time.monotonic() >= deadline:
            deadline_stop = True
            break
        sk = skeleton_of(markers, s) if markers else {}
        if sk.get("problem") and sk.get("outcome") and sk.get("engrams"):
            # the session marked this whole piece of work and saved its engram: the frame is
            # its own marks, written with NO model call.
            done.append(segment_key(turns, s))
            out.append({"start": s.start, "end": s.end, "problem": sk["problem"], "outcome": sk["outcome"],
                        "ruled_out": sk["ruled_out"], "engrams": sk["engrams"], "kind": "", "slots": {},
                        "ask": "", "marked": True})
            continue
        if budget is not None:
            est = (len(DRAFT_PROMPT) + min(asst[s.start] * 2, PROSE_CAP_CHARS)) \
                // CHARS_PER_TOKEN + _REPLY_TOKENS
            real = max(0, _llm.TOKENS_TOTAL - _before)
            predicted = max(est, real // spent["calls"]) if spent["calls"] else est
            if real + predicted > budget:
                break
        refused_before = _llm.unavailable_count()
        _last["reply"] = None
        if sk.get("problem") or sk.get("outcome"):
            f = refine(turns, s, sk, counted, cap=refine_cap)
        else:
            f = draft(turns, s, counted)
        if f and sk.get("engrams"):
            f["engrams"] = sk["engrams"]
        if _llm.unavailable_count() > refused_before:
            # 🚨 The endpoint REFUSED: this says nothing about the segment, so it is NOT
            # judged — recording it would skip it forever, and the next pass, making no call, would count an
            # empty attempt and retire the session. The pass stops: the next call would be refused too.
            break
        if _last["empty"]:
            # 🚨 A FAILED CALL IS NEVER A VERDICT. `_parse_reply` reads an empty reply and `NONE` alike, and
            # this recorded the segment as judged either way: a timeout burned it for good, exactly as if the model had
            # looked and found nothing. It stays a candidate; `FRAMING_MAX_ATTEMPTS` bounds the retries.
            failed += 1
            _last["empty"] = False
            continue
        done.append(segment_key(turns, s))
        if f:
            out.append(f)
        else:
            nothing[why_nothing(_last["reply"])] = nothing.get(why_nothing(_last["reply"]), 0) + 1
    return {"frames": out, "judged": done, "remaining": len(cands) - len(done), **spent, "nothing": nothing,
            "tokens_spent": max(0, _llm.TOKENS_TOTAL - _before), "deadline_stop": deadline_stop, "failed": failed}
