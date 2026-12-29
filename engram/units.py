"""ENGRAM'S OWN SERVICES REACH THE VERDICT."""
from __future__ import annotations

from engram import portable as _portable
import json
import os
import shutil
import subprocess
from pathlib import Path

from engram.quality import Fault, TODO_REPORT

#: The units watched: every loaded unit whose name matches. Engram's units are all `engram*` (`deploy/`, `persist`).
PATTERN = "engram*"
MANAGERS = ("system", "user")
_PROPS = ("Id", "ActiveState", "SubState", "NRestarts", "Result", "UnitFileState")


class ManagerUnreadable(RuntimeError):
    """A systemd manager that exists but could not be asked."""


#: systemd's own answer to "was this machine booted with systemd?" (`sd_booted(3)`): this directory exists.
SD_BOOTED = Path("/run/systemd/system")


def _have_systemctl() -> bool:
    """Is there a systemd here to ask? The program alone is not one: it is installed on machines systemd
    does not run.
    """
    return shutil.which("systemctl") is not None and SD_BOOTED.is_dir()


def _user_bus_env(env: dict) -> dict:
    """The runtime dir and bus of THIS uid's user manager — the inherited ones only when they are ours."""
    mine = f"/run/user/{_portable.getuid()}"
    cur = env.get("XDG_RUNTIME_DIR", "")
    try:
        if cur and os.stat(cur).st_uid == _portable.getuid():
            return {}
    except OSError:
        pass                                             # silent-ok: an unreadable dir is not ours; use the uid's own
    return {"XDG_RUNTIME_DIR": mine, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={mine}/bus"}


def _systemctl(manager: str, args: list[str]) -> str:
    """`systemctl [--user] <args>` → stdout. The ONE seam a test replaces."""
    env = dict(os.environ)
    cmd = ["systemctl", "--no-pager"]
    if manager == "user":
        cmd.append("--user")
        env.update(_user_bus_env(env))
    r = subprocess.run(cmd + args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, env=env)
    if r.returncode != 0 and not r.stdout.strip():
        raise ManagerUnreadable(f"{manager} manager: {(r.stderr or '').strip()[:160] or f'exit {r.returncode}'}")
    return r.stdout


def states() -> list[dict]:
    """Every loaded `engram*` unit in both managers: `{manager, unit, active, sub, restarts, result,
    file}`.
    """
    out: list[dict] = []
    unreadable: list[str] = []
    for manager in MANAGERS:
        try:
            listing = _systemctl(manager, ["list-units", PATTERN, "--all", "--plain", "--no-legend"])
            for name in [ln.split()[0] for ln in listing.splitlines() if ln.strip()]:
                props = dict(ln.split("=", 1) for ln in
                             _systemctl(manager, ["show", "-p", ",".join(_PROPS), name]).splitlines() if "=" in ln)
                out.append({"manager": manager, "unit": props.get("Id") or name,
                            "active": props.get("ActiveState", ""), "sub": props.get("SubState", ""),
                            "restarts": int(props.get("NRestarts") or 0), "result": props.get("Result", ""),
                            "file": props.get("UnitFileState", "")})
        except (ManagerUnreadable, OSError, subprocess.SubprocessError, ValueError) as exc:
            unreadable.append(f"{manager}: {exc}")
    if unreadable:
        exc = ManagerUnreadable("; ".join(unreadable))
        exc.partial = out                                # what WAS read is still judged
        raise exc
    return out


def _seen_path(root: Path) -> Path:
    from engram import health
    return health._path(root).with_suffix(".units.json")


def faults(root: Path) -> list[Fault]:
    """One `Fault("unit-<name>")` per engram unit that is not working, plus `units-unreadable` when a
    manager is.
    """
    from engram import paths
    if not _have_systemctl():
        return []
    out: list[Fault] = []
    try:
        found = states()
    except ManagerUnreadable as exc:
        found = getattr(exc, "partial", [])
        out.append(Fault("units-unreadable", 1, f"engram's systemd units could not be read ({exc})",
                         brief="engram's systemd units could not be read",
                         todo=TODO_REPORT))
    try:
        seen = json.loads(_seen_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}                                        # silent-ok: the first sample has nothing to compare against
    now = {}
    for s in found:
        key = f"{s['manager']}:{s['unit']}"
        now[key] = s["restarts"]
        short = s["unit"].removesuffix(".service")
        grew = s["restarts"] - int(seen.get(key, s["restarts"]))
        why = ""
        if s["active"] == "failed":
            why = f"FAILED (result {s['result'] or '?'})"
        elif s["sub"] == "auto-restart":
            why = f"CRASH-LOOPING (auto-restart, {s['restarts']} automatic restarts, result {s['result'] or '?'})"
        elif grew > 0:
            why = f"RESTARTED +{grew} since the last check ({s['restarts']} automatic restarts in all)"
        elif s["file"] == "enabled" and s["active"] == "inactive":
            why = "enabled but NOT RUNNING"
        if why:
            out.append(Fault(f"unit-{short}", max(1, grew), f"`{s['unit']}` ({s['manager']} unit) is {why}",
                             brief=f"`{s['unit']}` ({s['manager']} unit) is {why}",
                             todo=f"`systemctl{' --user' if s['manager'] == 'user' else ''} status {s['unit']}` shows why."))
    try:
        p = _seen_path(root)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths.atomic_write(p, json.dumps(now), private=True)
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("units", "remembering the units' restart counts", exc, advisory=False)
    return out
