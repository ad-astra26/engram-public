"""THE PAGE ID — `<kind>-<project>-<YYYYMMDD-HHMMSS>-<session8>[-<hash8>]`."""
from __future__ import annotations

import re

#: The kinds that are BORN in a session and therefore addressable by it.
SESSION_BORN = ("arc", "frame", "thread", "discussion")

DAY_ONLY = "000000"

#: Parsed from the RIGHT, because the PROJECT SLUG MAY CONTAIN THE SEPARATOR (`autokemp-danaj` is
#: live). A left split reads project `autokemp` with a date of `danaj` — silently. That defect was
#: caught once on the arc; this is where it must not return generalised.
_ID = re.compile(
    r"^(?P<kind>[a-z]+)-(?P<project>.+)-(?P<date>\d{8})-(?P<time>\d{6})-(?P<session>[0-9a-z]{1,8})"
    r"(?:-(?P<hash>[0-9a-f]{6,12}))?$")


def project_slug(project: str) -> str:
    """The project as it appears INSIDE an id — one home, so writing and matching agree."""
    from engram import naming
    from engram.projects import UNASSIGNED     # a session's project is sealed, at worst `unassigned` — never "unknown"
    return naming.page_name(project or UNASSIGNED, max_words=4, fallback=UNASSIGNED)


def stamp(when: str) -> str:
    """An ISO time (or a bare `YYYY-MM-DD`) → `YYYYMMDD-HHMMSS`."""
    raw = (when or "").strip()
    if not raw:
        return f"00000000-{DAY_ONLY}"
    date_part = raw[:10].replace("-", "")
    rest = raw[10:].lstrip("T").split("+")[0].rstrip("Z")
    time_part = rest.replace(":", "")[:6] if rest else DAY_ONLY
    return f"{date_part}-{time_part.ljust(6, '0')}"


def page_id(kind: str, project: str, when: str, session: str, content_hash: str = "") -> str:
    """The page's NAME, which is its id. `content_hash` is kept for the kind that already carried one, the
    frame.
    """
    out = f"{kind}-{project_slug(project)}-{stamp(when)}-{(session or 'unknown')[:8]}"
    return f"{out}-{content_hash[:8]}" if content_hash else out


def parse(name: str) -> dict | None:
    """The id's parts, or `None` when the name is not an id."""
    m = _ID.match(name or "")
    if not m:
        return None
    d = m.groupdict()
    if d["kind"] not in SESSION_BORN:
        return None
    d["day_only"] = d["time"] == DAY_ONLY
    d["at"] = (f"{d['date'][:4]}-{d['date'][4:6]}-{d['date'][6:]}"
               f"T{d['time'][:2]}:{d['time'][2:4]}:{d['time'][4:]}Z")
    return d
