"""ABSORB a near-identical page into its twin — the one-time reconciliation."""
from __future__ import annotations

import collections
import itertools
import re
from pathlib import Path

from engram import paths as _paths

ABSORB_FLOOR = 0.90

#: Below this many pages a corpus cannot be blocked usefully; compare it directly instead.
_BLOCK_MIN = 40

_TOKEN = re.compile(r"[a-z0-9]{3,}")


def _tokens(path: Path) -> set[str]:
    return set(_TOKEN.findall(path.read_text(encoding="utf-8", errors="ignore").lower()))


def _kind_of(path: Path) -> str:
    head = _paths.read_head(path, 900)
    for line in head.splitlines():
        if line.startswith("kind:"):
            return line.split(":", 1)[1].strip()
    return ""


def _pairs(names: list[str], toks: dict[str, set[str]]) -> list[tuple[str, str]]:
    """Candidate pairs, blocked on shared RARE tokens."""
    if len(names) < _BLOCK_MIN:
        return list(itertools.combinations(names, 2))
    df: collections.Counter = collections.Counter()
    for n in names:
        df.update(toks[n])
    rare = {w for w, c in df.items() if 2 <= c <= 20}
    inverted: dict[str, list[str]] = collections.defaultdict(list)
    for n in names:
        for w in list(toks[n] & rare)[:60]:
            inverted[w].append(n)
    shared: collections.Counter = collections.Counter()
    for bucket in inverted.values():
        if len(bucket) > 30:
            continue                      # a token in 30 pages is not rare enough to block on
        for a, b in itertools.combinations(sorted(bucket), 2):
            shared[(a, b)] += 1
    return [p for p, n in shared.items() if n >= 5]


def clusters(root: Path) -> list[list[str]]:
    """Groups of pages that are the same knowledge, largest page FIRST (the keeper)."""
    pages = {p.stem: p for p in (Path(root) / "pages").glob("*.md")}
    if not pages:
        return []
    kinds = {n: _kind_of(p) for n, p in pages.items()}
    toks = {n: _tokens(p) for n, p in pages.items()}
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_kind: dict[str, list[str]] = collections.defaultdict(list)
    for name, kind in kinds.items():
        by_kind[kind].append(name)
    for same_kind in by_kind.values():
        for a, b in _pairs(sorted(same_kind), toks):
            union = toks[a] | toks[b]
            if union and len(toks[a] & toks[b]) / len(union) >= ABSORB_FLOOR:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb

    grouped: dict[str, list[str]] = collections.defaultdict(list)
    for n in parent:
        grouped[find(n)].append(n)
    out = []
    for members in grouped.values():
        if len(members) > 1:
            # 🔑 KEEP THE LARGEST. The pages differ slightly, and the larger is the superset — keeping
            # the smaller would silently drop the turns only the bigger one holds.
            out.append(sorted(members, key=lambda n: (-pages[n].stat().st_size, n)))
    return out


_TURN = re.compile(r"(?m)^### ")
_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _units(kind: str, text: str) -> list[str]:
    """What a page HOLDS, in the units a merge may not lose: a discussion's turns (each `### ` block), an
    engram's slot values (`schema.parse_slots`, the inverse of the writer), else its paragraphs.
    Frontmatter is not content, and a discussion's header (event counts, redaction notes) restates its
    turns.
    """
    from engram import schema as _schema
    body = text.split("\n---\n", 1)[1] if text.startswith("---") and "\n---\n" in text else text
    if kind == "discussion" and _TURN.search(body):
        starts = [m.start() for m in _TURN.finditer(body)] + [len(body)]
        return [_norm(body[a:b]) for a, b in zip(starts, starts[1:])]
    try:
        slots = _schema.parse_slots(kind, body) if kind else {}
    except Exception as exc:                       # noqa: BLE001 — an unparsable page falls back to paragraphs
        from engram import logs as _logs
        _logs.swallowed("dedupe", f"reading the slots of a {kind or 'kindless'} page", exc, advisory=True)
        slots = {}
    if slots:
        return [_norm(v) for v in slots.values() if _norm(v)]
    return [u for u in (_norm(p) for p in re.split(r"\n\s*\n", body)) if u]


def _role(unit: str) -> str:
    """The role of a `### <at> · <role> …` turn unit, or `""`."""
    parts = unit.split(" · ", 2)
    return parts[1].split()[0].lower() if len(parts) > 1 and parts[1] else ""


def _faithful(root: Path, text: str) -> bool:
    """Does this transcript page read FAITHFUL against its own, existing transcript
    (`digest.rebuild_capture`, dry)?
    """
    from engram import digest as _digest
    m = re.search(r"^session:\s*(\S+)", text.split("\n---\n", 1)[0], re.M)
    return bool(m) and _digest.rebuild_capture(root, m.group(1))["verdict"] == "faithful"


def merge(root: Path, duplicate: str, survivor: str, *, apply: bool = False) -> dict:
    """merge `duplicate` INTO `survivor`, LOSSLESSLY, or refuse. `{verdict, missing, advice}`; `verdict` is
    `merged` · `would-merge` (dry run) · `lossy` (the duplicate holds a unit the survivor lacks: nothing
    moves).
    """
    from engram import rename as _rename
    from engram.store import Store
    pages = Path(root) / "pages"
    dpath, spath = pages / f"{duplicate}.md", pages / f"{survivor}.md"
    for p in (dpath, spath):
        if not p.exists():
            raise FileNotFoundError(f"no page named {p.stem!r}")
    if duplicate == survivor:
        raise ValueError("a page cannot be merged into itself")
    kind = _kind_of(dpath)
    if kind != _kind_of(spath):
        raise ValueError(f"{duplicate!r} is a {kind or 'kindless'} page and {survivor!r} is not: kind is identity")
    dtext, stext = dpath.read_text(encoding="utf-8"), spath.read_text(encoding="utf-8")
    have = set(_units(kind, stext))
    # B′ — a transcript page's ASSISTANT half is re-derivable from its transcript: it counts as kept when the
    # survivor reads faithful against one that EXISTS. Its user/tool half was recorded by hooks and is never re-derivable.
    rederivable = kind == "discussion" and _faithful(Path(root), stext)
    whole = _norm(stext.split("\n---\n", 1)[-1])
    # a turn must be ON the survivor as a turn; any other unit may sit anywhere in its text
    missing = [u for u in _units(kind, dtext) if u not in have and (kind == "discussion" and u.startswith("### ")
                                                                    or u not in whole)
               and not (rederivable and _role(u) == "assistant")]
    if missing:
        advice = "" if kind == "discussion" else (
            "carry them onto the survivor first, e.g. "
            f'`engram extend {survivor} --<slot> "<text>"`, then merge again')
        return {"verdict": "lossy", "missing": missing, "advice": advice}
    if not apply:
        return {"verdict": "would-merge", "missing": [], "advice": ""}
    _rename.rename_many(Store(Path(root)), [(duplicate, survivor)], into_existing=True)
    if kind == "discussion":
        _carry_captured(spath, dtext)
    return {"verdict": "merged", "missing": [], "advice": ""}


def _carry_captured(survivor: Path, duplicate_text: str) -> None:
    """B″ — a lossless merge proves the survivor holds every unit the duplicate did, so when the duplicate
    was a FINAL capture, the survivor is one too: its `rendered: checkpoint` stamp goes.
    `digest.captured_sessions` is the reader. A checkpoint merged into a checkpoint proves nothing, and
    the stamp stays.
    """
    from engram.digest import CHECKPOINT_STAMP
    from engram.paths import atomic_write
    stamp = re.compile(rf"^{re.escape(CHECKPOINT_STAMP)}\s*\n", re.M)
    if stamp.search(duplicate_text.split("\n---\n", 1)[0] + "\n"):
        return
    text = survivor.read_text(encoding="utf-8")
    front, sep, rest = text.partition("\n---\n")
    if sep and stamp.search(front + "\n"):
        atomic_write(survivor, stamp.sub("", front + "\n", count=1).rstrip("\n") + sep + rest)


def unmerge(root: Path, duplicate: str) -> None:
    """Undo a `merge`: move the duplicate back from `retired/` and seal its name as its OWN again. ⚠️
    Inbound links the merge rewrote stay on the survivor — which ones were the duplicate's is not
    recorded, and they still resolve.
    """
    from engram import rename as _rename
    from engram.frames import RETIRED_DIR
    from engram.store import Store
    gone = Path(root) / RETIRED_DIR / f"{duplicate}.md"
    back = Path(root) / "pages" / f"{duplicate}.md"
    if not gone.exists():
        raise FileNotFoundError(f"{duplicate!r} is not in {RETIRED_DIR}/ — nothing to unmerge")
    if back.exists():
        raise FileExistsError(f"a page named {duplicate!r} exists again — refusing to overwrite it")
    gone.replace(back)   # move-ok: a retired page moved back, never rewritten
    _rename.record(Store(Path(root)), duplicate, duplicate)


def reconcile(root: Path, *, apply: bool = False) -> list[tuple[str, str]]:
    """`(absorbed, keeper)` for every duplicate `clusters` finds that MERGES LOSSLESSLY. Writes nothing
    unless `apply`. A pair whose merge would lose something is left alone and SAID (`lossy_pairs`),
    never absorbed.
    """
    plan: list[tuple[str, str]] = []
    for group in clusters(root):
        keeper, losers = group[0], group[1:]
        for loser in losers:
            if merge(root, loser, keeper)["verdict"] == "would-merge":
                plan.append((loser, keeper))
    if apply:
        for loser, keeper in plan:
            merge(root, loser, keeper, apply=True)
    return plan


def lossy_pairs(root: Path) -> list[tuple[str, str, int]]:
    """`(duplicate, keeper, units missing)` for every cluster pair `reconcile` refuses — reported, never
    acted on.
    """
    out = []
    for group in clusters(root):
        for loser in group[1:]:
            r = merge(root, loser, group[0])
            if r["verdict"] == "lossy":
                out.append((loser, group[0], len(r["missing"])))
    return out
