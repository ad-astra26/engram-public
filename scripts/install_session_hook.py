#!/usr/bin/env python3
# not-a-gate: an installer
"""Install Engram's autosearch as a global Claude Code SessionStart hook (idempotent)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# the interpreter running THIS installer — the one that has `engram` importable — never a
# hardcoded `.venv/bin/python` (which is wrong the moment the venv lives elsewhere, silently pointing
# the hooks at a missing interpreter). Run the installer with the python that has engram.
PY = sys.executable
STORE = REPO / "store"


#: failures are LOGGED, not swallowed — a silently-broken hook is why "engram isn't loading" is
#: invisible. `|| true` still keeps a broken Engram from ever blocking a session.
LOG = "$HOME/.engram/hooks.log"


RECALL_SUBCOMMANDS = {"session-start"}


def _cmd(subcommand: str, log: str = LOG) -> str:
    """The hook command: never blocks a session, and never fails SILENTLY ( residual)."""
    if subcommand in RECALL_SUBCOMMANDS:
        message = (f'⚠ engram: {subcommand} did not complete, so this session started without '
                   f'recall. See {log} for the error.')
    else:
        # Notice level. It names WHAT failed and WHERE to look, and claims nothing else — an exit
        # code carries no cause, and inventing one is what made the old message wrong.
        message = f'engram: {subcommand} did not complete (see {log})'
    return (f'mkdir -p "$(dirname {log})"; exec 3>&1; '
            f'_e=$(PYTHONPATH={REPO} {PY} -m engram.cli --store {STORE} {subcommand} 2>&1 1>&3); '
            f'_r=$?; exec 3>&-; '
            f'[ -n "$_e" ] && printf \'%s %s: %s\\n\' "$(date -Is)" "{subcommand}" "$_e" >> {log}; '
            f'[ $_r -eq 0 ] || echo "{message}"')


#: The plugin manifest — the ONE definition of Engram's hook set. What each hook is FOR is
#: documented where it is declared, in the manifest; describing them a second time here would rebuild
#: the very duplication this indirection removes.
MANIFEST = REPO / "plugin" / "hooks" / "hooks.json"


def _hooks_from_manifest(manifest_path: Path = MANIFEST) -> list[tuple[str, str, str | None]]:
    """Engram's hook set, READ from the plugin manifest rather than restated here."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"cannot read the hook manifest at {manifest_path}: {exc}") from None

    hooks: list[tuple[str, str, str | None]] = []
    for event, groups in (manifest.get("hooks") or {}).items():
        for group in groups:
            matcher = group.get("matcher")
            for hook in group.get("hooks", []):
                if hook.get("command") != "engram":
                    continue  # a non-engram hook in our own manifest is not ours to install
                subcommand = " ".join(hook.get("args") or [])
                if subcommand:
                    hooks.append((event, subcommand, matcher))
    if not hooks:
        raise SystemExit(
            f"{manifest_path} declares no `engram` hooks — refusing to install an empty set. An "
            f"installer that cheerfully installs nothing is how a dead faculty reads as a live one.")
    return hooks


# import-ok: the plugin manifest IS this module's hook set; a read of the repo, no store and no model
HOOKS = _hooks_from_manifest()


def _limits_from_manifest(manifest_path: Path = MANIFEST) -> dict[tuple[str, str], int]:
    """The time limit each hook carries in the manifest, by (event, subcommand). A hook installed from here
    carries the same one: without it the hook runs under the terminal's own default, which is ten
    minutes in Claude Code.
    """
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {(event, " ".join(hook.get("args") or [])): hook["timeout"]
            for event, groups in (manifest.get("hooks") or {}).items()
            for group in groups for hook in group.get("hooks", [])
            if hook.get("command") == "engram" and isinstance(hook.get("timeout"), int)}

#: superseded (event, subcommand) hooks to PRUNE on install — session-end replaces session-close on
#: SessionEnd (close-only was a no-op boundary; it never digested).
SUPERSEDED = [("SessionEnd", "session-close")]


def _identifies(command: str, subcommand: str) -> bool:
    """Does this installed hook command BE the given subcommand?"""
    if "engram.cli" not in command:
        return False
    return re.search(rf"--store \S+ {re.escape(subcommand)}(?=\s|$)", command) is not None


def _prune(settings: dict, event: str, subcommand: str) -> bool:
    groups = settings.get("hooks", {}).get(event, [])
    before = len(groups)
    settings.setdefault("hooks", {})[event] = [
        g for g in groups
        if not any(_identifies(h.get("command", ""), subcommand) for h in g.get("hooks", []))
    ]
    return len(settings["hooks"][event]) != before


def _install(settings: dict, event: str, subcommand: str, matcher: str | None = None) -> str:
    command = _cmd(subcommand)
    limit = _limits_from_manifest().get((event, subcommand))
    groups = settings.setdefault("hooks", {}).setdefault(event, [])
    for group in groups:
        for hook in group.get("hooks", []):
            if _identifies(hook.get("command", ""), subcommand):
                hook["command"] = command  # refresh paths in place
                if limit:
                    hook["timeout"] = limit    # … and the limit: an entry written before the limits gets it now
                if matcher:
                    group["matcher"] = matcher
                return "↻"
    group = {"hooks": [{"type": "command", "command": command, **({"timeout": limit} if limit else {})}]}
    if matcher:                                          # PostToolUse needs a tool matcher
        group["matcher"] = matcher
    groups.append(group)
    return "✅"


def worktree_gitdir(repo: Path) -> Path | None:
    """The main checkout's git dir if `repo` is a LINKED WORKTREE, else `None`."""
    dotgit = repo / ".git"
    if not dotgit.is_file():
        return None
    try:
        first = dotgit.read_text(encoding="utf-8").strip().splitlines()[0]
    except (OSError, IndexError):
        return None
    return Path(first[len("gitdir:"):].strip()) if first.startswith("gitdir:") else None


def main() -> int:
    global STORE                      # `--store` reaims `_cmd`, which reads this at call time
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--settings", type=Path, default=Path.home() / ".claude" / "settings.json")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--store", type=Path, default=None,
                    help="install the hooks against THIS store instead of <repo>/store. The explicit "
                         "override for the one operator who genuinely means to install from a worktree.")
    args = ap.parse_args()

    if args.store is None and (gitdir := worktree_gitdir(REPO)) is not None:
        main_checkout = gitdir.parent.parent.parent if gitdir.parent.name == "worktrees" else None
        print(f"⛔ engram: refusing to install — {REPO} is a linked git WORKTREE.\n"
              f"   The hooks would be pointed at {STORE}, which is removed when this\n"
              f"   worktree is, leaving every session on this box with no recall.\n"
              + (f"   Run this from the main checkout instead: {main_checkout}\n"
                 if main_checkout else "")
              + f"   If you truly mean it, name the store explicitly: --store <path>",
              file=sys.stderr)
        return 2

    STORE = args.store.expanduser().resolve() if args.store else STORE

    if args.dry_run:
        for event, sub, matcher in HOOKS:
            print(f"{event}{f' [{matcher}]' if matcher else ''}: {_cmd(sub)}")
        return 0

    settings = json.loads(args.settings.read_text()) if args.settings.exists() else {}
    for event, sub in SUPERSEDED:
        if _prune(settings, event, sub):
            print(f"🗑  {event} · {sub} (superseded — removed)")
    for event, sub, matcher in HOOKS:
        mark = _install(settings, event, sub, matcher)
        print(f"{mark} {event} · {sub}")
    args.settings.parent.mkdir(parents=True, exist_ok=True)
    args.settings.write_text(json.dumps(settings, indent=2) + "\n")
    print(f"→ {args.settings}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
