"""What to do BY HAND about a fault Engram cannot repair — written when asked, never stored."""
from __future__ import annotations

import os
from pathlib import Path


def _bytes_under(folder: Path) -> int:
    """Bytes of every file under `folder`; a file that vanishes while it is read is not counted."""
    total = 0
    for base, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:  # silent-ok: a file removed mid-walk has no size to add; the sum is of what is there
                continue
    return total


def _same_filesystem(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:  # silent-ok: a folder that cannot be read is reported as not counted, in the note itself
        return False


def disk(root: Path) -> "list[str] | None":
    """`disk` — the space is the reader's to free; the note shows that what fills the disk is not Engram's."""
    import shutil
    from engram import disk as _disk
    from engram.paths import private_home_path
    h = _disk.headroom(root)
    if h["ok"]:
        return None
    root = Path(root)
    home = private_home_path()
    used = shutil.disk_usage(_disk.existing(root)).used
    store, pages = _bytes_under(root), _bytes_under(root / "pages")
    home_here = _same_filesystem(home, _disk.existing(root))
    home_bytes = _bytes_under(home) if home.is_dir() else 0
    rest = max(0, used - store - (home_bytes if home_here else 0))
    elsewhere = "" if home_here else "   (on another filesystem: not part of what is used here)"
    floor, free = _disk.human(h["floor"]), _disk.human(h["free"])
    return [
        f"disk: {free} free where the store is; the floor is {floor}",
        "",
        "What it means",
        "  The floor is a warning: Engram stops nothing at it. When the disk is full, writes",
        "  fail, and a failed write can leave an empty page or a cut record.",
        "",
        "What Engram cannot do",
        f"  Free space. Of the {_disk.human(used)} used on this filesystem ({h['mount']}), Engram holds:",
        f"    the store            {_disk.human(store)}   {root}   (pages {_disk.human(pages)})",
        f"    the engine's home    {_disk.human(home_bytes)}   {home}{elsewhere}",
        f"  The rest, {_disk.human(rest)}, is not Engram's.",
        "",
        "By hand",
        "  1. Free space on this filesystem, outside those two folders, until more",
        f"     than {floor} is free.",
        "  2. Do not delete files inside the store to make room.",
        "  3. If this disk is meant to run this full, lower the floor:",
        "       engram config-set disk_floor_mb <MB>",
        "",
        "How you know",
        "  `engram doctor` shows its disk row green. Nothing needs running afterwards.",
    ]


#: The most pages a note lists under one heading; the count above the list is always the whole one.
LISTED = 20


def _listed(rows: "list[str]") -> "list[str]":
    return rows[:LISTED] + ([f"    … and {len(rows) - LISTED} more"] if len(rows) > LISTED else [])


def unreadable_pages(root: Path) -> "list[str] | None":
    """`unreadable-pages` — `engram repair` sets a page aside; only the reader can mend what it said."""
    from engram import disk as _disk, ids as _ids, repair as _repair
    from engram.store import Store
    store = Store(root)
    now = store.unreadable_pages()
    aside = [side for side in sorted(store.pages_dir.glob("*.md" + _repair.SIDECAR_SUFFIX))
             if not side.with_name(side.name[: -len(_repair.SIDECAR_SUFFIX)]).exists()]
    if not now and not aside:
        return None

    def size_of(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:  # silent-ok: a file that cannot be sized is listed with the files that hold text, to be opened
            return -1

    def what_it_was(side: Path) -> str:
        """An empty page said by what it was: a page born in a session carries that in its name (`ids.parse`)."""
        born = _ids.parse(side.name[: -len(".md" + _repair.SIDECAR_SUFFIX)])
        if born:
            said = (f"0 bytes · a session's own {born['kind']} page: Engram made it from the session, "
                    f"there is nothing to save again")
            if born["kind"] == "discussion":           # set aside, its session is one without a page: that note's half
                said += " (`engram doctor sessions-without-page` says whether it comes back)"
            return said
        return "0 bytes · a page someone saved: save it again with `engram save`, or leave it set aside"

    pages = store.pages_dir
    head = (f"unreadable-pages: {len(now)} page(s) cannot be read and are left out of every search" if now
            else "unreadable-pages: no page is unreadable now")
    if aside:
        head += f"; {len(aside)} set aside by `engram repair`"
    lines = [head, ""]
    if now:
        lines += ["  Cannot be read now"] + _listed([f"    {name}   {why}" for name, why in now]) + [""]
    holds_text = [side for side in aside if size_of(side) != 0]
    empty = [side for side in aside if size_of(side) == 0]
    if holds_text:
        lines += ["  Set aside, text still in the file"] + _listed(
            [f"    {side}   {_disk.human(max(0, size_of(side)))}" for side in holds_text]) + [""]
    if empty:
        lines += ["  Set aside, nothing to bring back from the file"] + _listed(
            [f"    {side}   {what_it_was(side)}" for side in empty]) + [""]
    return lines + [
        "What Engram can do",
        f"  `engram repair` sets each unreadable page aside as <name>.md{_repair.SIDECAR_SUFFIX} beside it. Nothing is",
        "  deleted, and the store is whole again without these pages.",
        "",
        "What it cannot do",
        "  Bring back what a page said. A 0-byte file holds nothing.",
        "",
        "By hand, for a page whose text is still there",
        "  1. Set the unreadable pages aside:",
        "       engram repair",
        f"  2. Open {pages}{os.sep}<name>.md{_repair.SIDECAR_SUFFIX} and mend it: a page opens with a header",
        "     between two `---` lines, and the header names the page's `kind`.",
        f"     Save it as {pages}{os.sep}<name>.md",
        "  3. Make the page findable again:",
        "       engram reindex",
        "",
        "By hand, for a 0-byte page",
        "  Its text is not in this file. A page someone saved can be saved again with `engram save`,",
        "  or left set aside. A session's own page was made by Engram from the session: there is",
        "  nothing to save again.",
        "",
        "How you know",
        "  `engram doctor` no longer lists the page, and `engram ask \"<name>\"` opens it.",
    ]


def sessions_without_page(root: Path) -> "list[str] | None":
    """`sessions-without-page` — a session nothing was kept of; only its transcript, or the reader's own
    prompts, can bring any of it back. Per session: what is left, and which of the two ways that leaves
    open.
    """
    from engram import cli as _cli, quality as _quality
    from engram.advise import adapters as _adapters
    found = _quality.sessions_without_page(root)
    past = found["lost_old"]                            # lost longer ago than a session is warned of: listed all the same
    lost, coming = found["lost"] + past, found["recoverable"] + found["waiting"]     # both are being paged
    if not lost and not coming:
        return None
    todo, _projects, real = _cli.backfill_prompts_plan(root)
    place = _adapters.get().transcript_place()

    def when(s) -> str:
        return (s.start or "")[:16].replace("T", " ") or "an unknown time"

    lines = [f"sessions-without-page: {len(lost) + len(coming)} session(s) are over and no page holds them", ""]
    for s in lost[:LISTED]:
        n = len(real.get(s.alias, []))
        prompts = "nothing" if n == 0 else f"{n} prompt{'' if n == 1 else 's'}"
        way = ("route B" if s.alias in todo else "route A only") if place else (
            "route B" if s.alias in todo else "nothing on this machine holds it")
        aged = f" · over {_quality.LOSS_WARNED_DAYS} days ago, no longer a warning" if s in past else ""
        lines += [f"  {s.id[:8]}  started {when(s)} · project {s.project or 'unknown'} · terminal id {s.alias or 'none'}{aged}",
                  "            transcript: not where the terminal keeps them",
                  f"            your prompt log: {prompts}          → {way}",
                  ""]
    if len(lost) > LISTED:
        lines += [f"  … and {len(lost) - LISTED} more", ""]
    if coming:
        lines += ["  Nothing to do for these: what was said is still on this machine, and the next hourly cycle",
                  f"  writes each a page ({_quality._paged_a_cycle()})"] + _listed(
                      [f"    {s.id[:8]}  started {when(s)} · project {s.project or 'unknown'}" for s in coming]) + [""]
    if not lost:
        return lines + ["How you know", "  `engram doctor` no longer counts the session."]
    lines += ["What Engram cannot do",
              "  Rebuild a conversation whose transcript is gone.",
              "",
              "By hand"]
    if place:
        lines += ["  A. You have a copy of the transcript: put it back as",
                  f"       {place}",
                  "     The next hourly cycle writes the page. Nothing to run."]
    lines += [f"  {'B' if place else 'A'}. No copy: your own prompts can rebuild a page, for a session with at least two of",
              "     them in the terminal's log. Such a page holds your prompts only, not the answers.",
              "     To see what would be written:",
              "       engram backfill-prompts",
              "     To write those pages:",
              "       engram backfill-prompts --apply",
              "",
              "How you know",
              "  `engram doctor` no longer counts the session."]
    return lines


#: The rows of `engram doctor` that hold the causes of a failing hook a reader can remove — `doctor.report` prints them.
HOOK_ROWS = ("engine", "release", "format", "hooks")


def hook_failures(root: Path) -> "list[str] | None":
    """`hook-failures` — a DIAGNOSIS: nothing repairs a hook from here. The failures of the window grouped
    by hook and by error, under each hook what it does and what is missing while it fails (the hooks'
    own record, `hooks_contract`), then the one step and what to do with its answer.
    """
    from engram import cli as _cli, hooks_contract as _contract, quality as _quality
    entries = _quality.hook_failures_recent()
    if not entries:
        return None
    hours = int(_quality.HOOK_FAILURE_WINDOW_S // 3600)
    by_hook: dict = {}
    for e in entries:
        by_hook.setdefault(e["hook"], {}).setdefault(e["error"], []).append(e["at"])

    def times(n: int) -> str:
        return f"{n} time{'' if n == 1 else 's'}"

    def what(hook: str) -> "list[str]":
        does = [f"at {event}: {lost}" for table in (_contract.REQUIRED, _contract.ADVISED)
                for event, rows in table.items() for sub, lost in rows if sub.split()[0] == hook]
        if does:
            return does
        if hook in _cli.HOOK_SPAWNED:
            return ["a command a hook starts in the background, not a hook the terminal runs itself."]
        if hook in _cli.HOOK_LEGACY:
            return ["a hook an older copy of the plugin still runs; the current one does not."]
        return ["not one of Engram's hooks by name: the line comes from the command that starts them."]

    n_lines = sum(len(e["lines"]) for e in entries)
    lines = [f"hook-failures: {n_lines} failure line(s) in the last {hours} h: "
             f"{len(entries)} failed run(s) of {len(by_hook)} hook(s)",
             f"  the file: {_quality.hooks_log_file()}",
             "",
             "What it means",
             "  A hook is a command the terminal runs for Engram at a moment of the session. A hook that fails never",
             "  stops the session: what it was there to do did not happen that time.",
             ""]
    for hook, errors in sorted(by_hook.items(), key=lambda kv: -sum(len(v) for v in kv[1].values())):
        total = sum(len(v) for v in errors.values())
        lines.append(f"  {hook or '(no hook named)'} · failed {times(total)}")
        for error, ats in sorted(errors.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"      {times(len(ats))}, the last {max(ats).replace('T', ' ')} UTC: {error}")
        lines += ["      what it is there for:"] + [f"        {row}" for row in what(hook)]
        lines.append("")
    lines += ["What Engram cannot do",
              "  Repair a hook from here: a hook runs in the terminal's process, outside the daemon.",
              "",
              "By hand",
              "  1. Read the error under each hook. Where it names its own cause and a command, that is the repair.",
              "  2. See whether the install is whole:",
              "       engram doctor",
              "     Its rows " + ", ".join(f"`{r}`" for r in HOOK_ROWS) + " hold the causes you can remove.",
              "  3. All four rows fine and new lines still come: that is a defect in Engram. Report the lines above.",
              "",
              "How you know",
              f"  The row clears {hours} h after the last failure line."]
    return lines


#: Fault name → its note. A fault's sentence that names `engram doctor <name>` has an entry here, and every entry is
#: named by its fault's sentence; a test holds both ways.
NOTES = {
    "disk": disk,
    "unreadable-pages": unreadable_pages,
    "sessions-without-page": sessions_without_page,
    "hook-failures": hook_failures,
}
