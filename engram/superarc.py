"""The `superarc` — ONE derived page per project."""
from __future__ import annotations

import re
from pathlib import Path

from engram import arc as _arc_id
from engram import pending as _pending

#: How many "worth returning to" rows the tail may carry. The head is the newest arc and ALL open
#: promises — those are never truncated, because a promise you cannot see is a promise you will break.
TOP_N = 5

_LINKS = re.compile(r"^links:\s*\[(.*?)\]\s*$", re.M)


INFLATION_SHARE = 1 / 3

INFLATION_MIN = 4
_ENDED = re.compile(r"^ended:\s*(.+?)\s*$", re.M)


def _slot(body: str, name: str) -> str:
    """One slot, read through the SCHEMA — the one reader, derived from what `render` writes."""
    from engram import schema as _schema
    try:
        return (_schema.parse_slots("arc", body).get(name) or "").strip()
    except Exception:                          # silent-ok: a superarc may not fail on one bad page
        return ""


def _did(text: str) -> str:
    """The arc's `did` — which is the body LEDE, not a labelled slot."""
    _, _, body = text.partition("\n---\n")
    for line in (body or text).split("\n"):
        line = line.strip()
        if line and not line.startswith(("**", "#", "---")):
            return line
    return ""


def _rank(priority: str, source: str = "") -> tuple[int, int]:
    """Sort key for an owed promise. Lower sorts first."""
    p = (priority or "").strip().lower()
    tier = {"high": 0, "low": 1, "deferred": 2}.get(p, 1)
    return (tier, 0 if (source or "").strip().lower() == "stated" else 1)


def _links_of(text: str) -> list[str]:
    """The arc's `links:` list, read from the FRONTMATTER BLOCK — never a byte window."""
    block = text.split("\n---\n", 1)[0] if text.startswith("---") else text
    m = _LINKS.search(block)
    return [x.strip() for x in (m.group(1) if m else "").split(",") if x.strip()]


def _arcs(root: Path, project: str) -> list[dict]:
    """Every `arc` page for the project, newest first by `ended`."""
    out: list[dict] = []
    pages = Path(root) / "pages"
    if not pages.exists():
        return out
    slugs = set(_arc_id.slugs_of(root, project))      # with the names merged into this project
    for path in sorted(pages.glob("arc-*.md")):
        ident = _arc_id.parse_id(path.stem)
        if not ident or ident["project"] not in slugs:
            continue
        head = path.read_text(encoding="utf-8", errors="ignore")
        if "kind: arc" not in head[:400]:
            continue
        m = _ENDED.search(head[:400])
        out.append({"name": path.stem, "ended": (m.group(1) if m else ident["at"]),
                    "did": _did(head), "next": _slot(head, "next"),
                    # HOW the `next` got there decides whether it is owed. Frontmatter, not
                    # a slot — provenance is the writer's to record, never the author's to claim.
                    "next_source": _arc_id.source_in(head, "next"),
                    # `next` is the one BLOCKER; `also` is what else this session leaves
                    # owed. Without reading it here a session could contribute exactly ONE owed item
                    # and the rest were lost — the loss the slot exists to stop.
                    "also": _slot(head, "also"),
                    "priority": _slot(head, "priority"),
                    "priority_source": _slot(head, "priority_source"),
                    "tripwire": _slot(head, "tripwire"), "closes": _slot(head, "closes"),
                    "links": _links_of(head),
                    "session": next((l.split(":", 1)[1].strip() for l in head.splitlines()
                                     if l.startswith("session:")), "")})
    return sorted(out, key=lambda a: (_arc_id.ended_key(a["ended"]), a["name"]), reverse=True)


def _used(root: Path, names: set) -> dict:
    """The `used` axis per page — distinct questions answered. `{}` when it cannot be read."""
    try:
        # 🚨 read from `index_entries()`, which DELIBERATELY carries no `used` — every page read 0, so the tail
        # below was empty in every project while 34 real arcs had answered questions. The axis has ONE definition.
        from engram import rename as _rename
        from engram.store import Store
        store = Store(root)
        counts = store._cite_counts(_rename.rename_map(store))
        return {name: int(counts.get(name, 0)) for name in names}
    except Exception:      # silent-ok: utilisation is an ENRICHMENT; its absence must not lose the view
        return {}


def derive(root: Path, project: str) -> dict:
    """The three answers, as data. Rendered by `build`; returned separately so it can be tested and
    computed over without parsing prose back out of a page.
    """
    arcs = _arcs(root, project)
    closed: set = set()
    for a in arcs:
        # The asymmetry: the assistant PROPOSES closure by naming ids; the deterministic gate
        # may only refuse. Closure is never inferred by fuzzy-matching a later arc's prose — that
        # would let a passing mention of the same words retire a promise nobody kept.
        closed.update(x.strip() for x in a["closes"].split(",") if x.strip())
    for a in arcs:
        a["claimed_by"] = next((b["name"] for b in arcs
                                if a["name"] in {x.strip() for x in b["closes"].split(",")}), "")
    promises = [a for a in arcs if _arc_id.is_a_promise(a["next"], a.get("next_source", ""))]
    speaking = promises[0]["name"] if promises else ""
    owed = [a for a in promises if a["name"] == speaking or a["claimed_by"]          # claimed: still SHOWN as claimed
            or (a["priority"] or "").strip().lower() == "deferred"]
    earlier = [a for a in promises if a["name"] != speaking and not a["claimed_by"]
               and (a["priority"] or "").strip().lower() != "deferred"]
    # an `also` item is owed too. The superarc derived *what is owed* from `next` ALONE, so
    # a session could contribute exactly ONE item however many it named; the rest were lost. They
    # inherit the arc's priority and are marked so a reader can tell the blocker from the remainder.
    for _bucket in (owed, earlier):
        for _a in list(_bucket):
            for _item in [i.strip() for i in (_a.get("also") or "").split("|") if i.strip()]:
                _bucket.append({**_a, "next": _item, "also": "", "is_also": True})
    owed.sort(key=lambda a: (bool(a["claimed_by"]),                    # still-open first
                             _rank(a["priority"], a["priority_source"]), _arc_id.ended_key(a["ended"])))
    deferred = [a for a in owed
                if (a["priority"] or "").strip().lower() == "deferred" and not a["claimed_by"]]
    open_now = [a for a in owed if not a["claimed_by"]]
    high = [a for a in open_now if (a["priority"] or "").strip().lower() == "high"]
    inflated = (len(open_now) >= INFLATION_MIN
                and (len(high) / len(open_now)) > INFLATION_SHARE)
    used = _used(root, {a["name"] for a in arcs})
    # ⚠️ HEAD = RECENCY, TAIL = UTILISATION, and the cold start is why: a new arc has `used: 0`, so
    # under pure utilisation **the session I most need would rank LAST**. The newest arc is already
    # the head, so the tail excludes it rather than repeating it.
    worth = sorted((a for a in arcs[1:] if used.get(a["name"], 0) > 0),
                   key=lambda a: -used.get(a["name"], 0))[:TOP_N]
    settled, settled_more = [], 0
    if arcs and arcs[0]["links"]:
        from engram.store import Store as _Store
        settled, settled_more = _arc_id.settled_view(_Store(root), arcs[0]["links"])
    return {"project": project, "current": arcs[0] if arcs else None, "settled": settled, "settled_more": settled_more,
            "owed": owed, "earlier": earlier, "deferred": deferred, "worth": worth, "used": used,
            "total": len(arcs), "open": len(open_now), "high": len(high), "inflated": inflated}


def render(d: dict) -> str:
    """The page body. The three questions, in the order a reader needs them."""
    cur = d["current"]
    lines = [f"# Where am I — `{d['project']}`", ""]
    if cur:
        lines += [f"**{cur['name']}** · ended `{cur['ended']}`", "",
                  ("**Did:** — the last session did not author one —"
                   if _arc_id.is_unauthored(cur["did"]) else f"**Did:** {cur['did']}"), "",
                  ("**Next:** — the last session did not author one —"
                   if _arc_id.is_unauthored(cur["next"]) else f"**Next:** {cur['next']}"), ""]
        # WHAT THE SESSION SETTLED, as walkable links. This is the line that turns the
        # links an arc stores into the few fast greps they exist to be: one hop from "where am I"
        # to what was decided and what was deliberately not done, without an `ask` and without a scan.
        if d.get("settled"):
            lines += ["**Settled:**", ""] + [f"- {k} · [[{n}]]" + (f" — {lab}" if lab else "") for n, k, lab in d["settled"]]
            if d.get("settled_more"):
                lines.append(f"- +{d['settled_more']} more settled · `engram ask --session {cur.get('session', '')}`")
            lines.append("")
    else:
        lines += ["No arc has been written for this project yet.", ""]

    lines += ["## What is owed", ""]
    if d["inflated"]:
        # Required: say that the priorities are inflated rather than sort by them.
        lines += [f"> ⚠️ **{d['high']} of {d['open']} open promises are `high`** — above a third, so "
                  f"the labels have stopped meaning anything. Read this list by its CONTENT, not by "
                  f"its order.", ""]
    _open = [a for a in d["owed"] if not a["claimed_by"]]
    if _open:
        for a in _open:
            src = f" ({a['priority_source']})" if a["priority_source"] else ""
            lines.append(f"- **{a['priority']}{src}** — {a['next']}  \n"
                         f"  ↳ `{a['name']}` · ended `{a['ended']}`")
    else:
        lines.append("Nothing is open — every `next` has been claimed done by a later arc.")

    # what older arcs promised and the newest did not carry: kept, shown, never owed.
    if d.get("earlier"):
        lines += ["", "## Earlier promises — not carried forward", "",
                  "> Owed is what the newest authored arc says. These were promised by older arcs and not restated "
                  "since; they are history, kept so nothing is lost.", ""]
        for a in d["earlier"]:
            lines.append(f"- {a['next']}  \n  ↳ `{a['name']}` · ended `{a['ended']}`")

    # the register that answers what the repo cannot: what we deliberately did NOT do.
    lines += ["", "## Deliberately not done — and what would change that", ""]
    if d["deferred"]:
        for a in d["deferred"]:
            lines.append(f"- {a['next']}  \n  ⏳ **until:** {a['tripwire'] or '— no tripwire —'}  \n"
                         f"  ↳ `{a['name']}` · ended `{a['ended']}`")
    else:
        lines.append("Nothing is deferred.")

    # claimed, not proven. Shown, never deleted: the system cannot verify a prose promise.
    _claimed = [a for a in d["owed"] if a["claimed_by"]]
    if _claimed:
        lines += ["", "## Claimed done (a claim, not a proof)", ""]
        for a in _claimed:
            lines.append(f"- ~~{a['next']}~~  \n  ↳ `{a['name']}` · claimed by `{a['claimed_by']}`")

    lines += ["", "## What proved worth returning to", ""]
    if d["worth"]:
        for a in d["worth"]:
            lines.append(f"- `{a['name']}` (used {d['used'].get(a['name'], 0)}) — {a['did']}")
    else:
        lines.append("No arc has answered a question yet — the tail ranks by the `used` axis, and it "
                     "stays empty rather than inventing an order.")
    return "\n".join(lines) + "\n"


#: the sections a session-start frame carries IN FULL: where I am and what is owed. Every other section is one
#: handle line — its count and where to open it — never cut text and never the whole page.
LEAD_SECTIONS = ("What is owed",)


def bounded_frame(text: str, path: Path, project: str) -> str:
    """The superarc as a session-start frame: the "Where am I" head and `LEAD_SECTIONS` in full; each other
    `## ` section as ONE line — its item count and how to open it. After a compaction this replaced the
    whole page (48 KB in one start, 24 KB of it older arcs' promises).
    """
    body = text.split("\n---\n", 1)[-1] if text.startswith("---") else text
    parts = re.split(r"(?m)^(?=## )", body)
    out = [parts[0].rstrip()] if parts and not parts[0].startswith("## ") else []
    handles: list[str] = []
    for part in parts[1:] if out else parts:
        title = part.splitlines()[0][3:].strip()
        if any(title.startswith(t) for t in LEAD_SECTIONS):
            out.append(part.rstrip())
            continue
        n = sum(1 for l in part.splitlines() if l.startswith("- "))
        if n:
            handles.append(f"- {title}: **{n}** — open `{path}` or `engram ask \"{page_name(project)}\"`")
    if handles:
        out.append("## Also in the superarc — open any of them when it matters\n\n" + "\n".join(handles))
    return "\n\n".join(out) + "\n"


def page_name(project: str) -> str:
    """ONE page per project, so a rebuild REPLACES rather than accumulates."""
    return f"superarc-{project}"


def build(root: Path, project: str) -> Path:
    """Rebuild the project's superarc from its arcs. Returns the page path."""
    d = derive(root, project)
    pages = Path(root) / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    path = pages / f"{page_name(project)}.md"
    _pending.write_page(
        path,
        f"---\nname: {page_name(project)}\nkind: superarc\nprojects: [{project}]\n"
        f"arcs: {d['total']}\nowed: {len(d['owed'])}\n---\n\n{render(d)}", credentials=_pending.WRITER)
    return path
