"""PATTERNS — memoized traversals. Only the DEFINITION is stored; everything else is derived."""
from __future__ import annotations

import json
import time
from pathlib import Path

from engram.patterns import schema

DIRNAME = "patterns"

NEW, TESTING, FULL = "new", "testing", "full"

HIT_SCORE, MISS_SCORE = 1.0, -0.5

#: Score at which a pattern earns the next rung. Also unvalidated.
TESTING_AT, FULL_AT = 1.0, 3.0


def patterns_dir(root: Path, ptype: str = "") -> Path:
    d = Path(root) / DIRNAME
    return d / ptype if ptype else d


def pattern_id(ptype: str, guard: dict, steps: list) -> str:
    """`hash(type + guard + steps)` — stable and RE-DERIVABLE, so the same walk compiles to the same
    pattern on any device. Identity from content is what lets two devices converge without a merge.
    """
    from engram.chain import content_hash
    return content_hash(json.dumps([ptype, guard, steps], sort_keys=True))[:16]


def save(root: Path, ptype: str, guard: dict, steps: list, outcome: dict,
         projects: list[str] | None = None, source: str = "daemon") -> str:
    """Write the DEFINITION. Returns the id. Nothing volatile is written — see the module docstring."""
    spec = schema.get(ptype)
    missing = [f for f in spec.guard if not guard.get(f)]
    if missing:
        raise ValueError(f"a {ptype!r} pattern needs {missing} in its guard — a pattern without its "
                         f"guard fires anywhere")
    pid = pattern_id(ptype, guard, steps)
    rec = {"id": pid, "type": ptype, "guard": guard, "steps": list(steps), "outcome": outcome,
           "projects": list(projects or []),
           "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "source": source}
    d = patterns_dir(root, ptype)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{pid}.json"
    from engram.paths import atomic_write
    atomic_write(p, json.dumps(rec, indent=1, sort_keys=True))     # the one write-aside home
    return pid


def all_patterns(root: Path) -> list[dict]:
    out: list[dict] = []
    d = patterns_dir(root)
    if not d.exists():
        return out
    for p in sorted(d.rglob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("id"):
            out.append(rec)
    return out


def revoke(root: Path, pid: str) -> bool:
    """Delete a pattern's definition. Used by the `negative` revocation — an EVENT, not decay."""
    for p in patterns_dir(root).rglob(f"{pid}.json"):
        try:
            p.unlink()
            return True
        except OSError:
            return False
    return False


# ── STAGE — DERIVED from sealed evidence, never stored ────────────────────────────────────────────

def score(root: Path, pid: str) -> float:
    """`+1` per precise use, `−0.5` per use-but-miss — derived from the sealed advise chain."""
    from engram.advise import ledger as _ledger
    from engram.store import Store
    store = Store(root)
    offered = _ledger.offered_by_pattern(store)
    used = _ledger.used_pages(store)
    hits = misses = 0
    for (pattern, page), n in offered.items():
        if pattern != pid:
            continue
        if page in used:
            hits += n
        else:
            misses += n
    return hits * HIT_SCORE + misses * MISS_SCORE


def stage(root: Path, pid: str) -> str:
    """`new` / `testing` / `full` — DERIVED live from the score. Never written to the file."""
    s = score(root, pid)
    if s >= FULL_AT:
        return FULL
    if s >= TESTING_AT:
        return TESTING
    return NEW


def may_shortcut(root: Path, pattern: dict) -> bool:
    """"""
    return schema.may_shortcut(pattern.get("type", "")) and stage(root, pattern["id"]) == FULL


def steps_skipped(pattern: dict, full_traversal: int = 4) -> int:
    """How much of the traversal this pattern skips — Q5 's measure of a pattern's whole value."""
    return max(0, full_traversal - len(pattern.get("steps") or []))


# ── E/18 — STAGE-BOUND POWER, applied on the hot path ────────────────────────────────────────────

def signature_of(ask: str) -> str:
    """The guard key for an ask — the **key-token SET**, per `E` decision 3."""
    from engram import keys
    return " ".join(sorted(set(keys.keys_for(ask or ""))))


def matching(root: Path, ptype: str, guard: dict) -> list[dict]:
    """Every pattern of `ptype` whose declared guard fields ALL match. Exact, never fuzzy."""
    spec = schema.get(ptype)
    out = []
    for pat in all_patterns(root):
        if pat.get("type") != ptype:
            continue
        g = pat.get("guard") or {}
        if all(g.get(f) == guard.get(f) for f in spec.guard):
            out.append(pat)
    return out


def consult(root: Path, ask: str, candidates: list[str],
            project: str = "", raw_command: bool = False, in_scope=None) -> tuple[list[str], str]:
    """The hot-path call: `(candidates, via_pattern)`. **Power is bound to stage.**."""
    hits = matching(root, "path", {"ask_signature": signature_of(ask)})
    if raw_command:
        from engram import commands as _commands
        key = _commands.signature_key(ask)
        if key:
            hits = hits + matching(root, "command", {"command_node": key})
    if in_scope is not None:
        # a pattern leads to a PAGE, so it has a part in an answer only where that page may be offered.
        # `in_scope` is the caller's own answer to that (the advisor's one filter: the page's projects, or its
        # scope), so there is one definition of it. Without this a pattern was credited for another page's offer.
        hits = [p for p in hits if in_scope((p.get("outcome") or {}).get("name") or "")]
    if project:
        from engram import projects as _projects
        names = _projects.merged_into(root)
        hits = [p for p in hits if p["type"] == "path" or not p.get("projects")
                or project in {names.get(x, x) for x in p["projects"]}]
    if not hits:
        return candidates, ""

    # Strongest evidence first, so a `full` pattern is preferred over a `testing` one that also matches.
    hits.sort(key=lambda p: score(root, p["id"]), reverse=True)
    for pat in hits:
        name = (pat.get("outcome") or {}).get("name") or ""
        if not name:
            continue
        st = stage(root, pat["id"])
        if st == FULL and schema.may_shortcut(pat["type"]):
            return [name], pat["id"]                       # SHORTCUT — the traversal is skipped
        if st == TESTING and name in candidates:
            return [name] + [c for c in candidates if c != name], pat["id"]

    for pat in hits:
        if (pat.get("outcome") or {}).get("name"):
            return candidates, pat["id"]                   # `new` — inert, but MEASURABLE
    return candidates, ""
