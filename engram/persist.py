"""Persistence — keep the daemon alive without anyone remembering to."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TypedDict

from engram import config as _config

#: idempotency marker — the ONE watchdog line carries it, so a re-install replaces rather than appends.
WATCHDOG_MARKER = "# engram-watchdog"


def _release_path() -> str:
    """`<home>/releases/current` — what the daemon imports; a missing one is simply skipped by Python."""
    from engram import release as _release
    return str(_release.releases_dir() / "current")


def _interp(interp: str | None) -> str:
    return interp or sys.executable            # the python running init — has engram importable


def systemd_unit(root: Path, interp: str | None = None) -> str:
    return (
        "[Unit]\n"
        "Description=Engram — the knowledge daemon\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={_interp(interp)} -m engram.cli daemon\n"   # cadence AND store: config
        # the daemon — and every lane child, which inherits it — starts on the RELEASE, never the working tree.
        f"Environment=PYTHONPATH={_release_path()}\n"
        "Restart=always\nRestartSec=30\n"
        # DERIVED from config, the one home. A literal here was a second
        # definition that had already drifted 4x below the installed unit.
        f"MemoryMax={_config.load(root).daemon_memory_max}\n"
        f"CPUQuota={_config.load(root).daemon_cpu_quota}\n\n"                       # the one home
        "[Install]\nWantedBy=default.target\n"
    )


def cron_line(root: Path, interp: str | None = None) -> str:
    """The crontab line `engram init` installs where there is no systemd: a SHIM that runs `engram
    watchdog`.
    """
    from engram import paths
    home = f'ENGRAM_HOME="{paths.private_home_path()}" ' if os.environ.get("ENGRAM_HOME") else ""
    return (f'*/5 * * * * cd / && {home}PYTHONPATH="{_release_path()}" {_interp(interp)} -m engram.cli --store "{root}" '
            f'watchdog  {WATCHDOG_MARKER}')


def checks_liveness_itself(line: str) -> bool:
    """Does this crontab line decide "is the daemon up?" itself, instead of asking `engram watchdog`?"""
    return "daemon.pid" in line


def stale_watchdog_lines(root: Path, interp: str | None = None, read_crontab=None) -> list[str]:
    """The crontab's `WATCHDOG_MARKER` lines that are not the line `engram init` would write now."""
    current = cron_line(root, interp)
    return [ln for ln in (read_crontab or _read_crontab)().splitlines()
            if WATCHDOG_MARKER in ln and ln.strip() != current]


def _replaced_note(old: str, new: str) -> str:
    """What `engram init` says when it replaces a watchdog line — in words, because the user did not write
    either.
    """
    if checks_liveness_itself(old):
        why = ("An older engram wrote it, and it checks the daemon by reading daemon.pid itself. This engram records\n"
               "    the daemon differently (its pid AND its start time), which that line cannot read: it would decide\n"
               "    the daemon is down and start it again every 5 minutes. The new line only runs `engram watchdog`,\n"
               "    which ships with engram and is updated with it, so it will not need replacing again.")
    else:
        why = "It ran engram for a different interpreter or store than this install."
    return (f"  ⚠ persistence: replaced the engram watchdog line in your crontab.\n"
            f"    It was:  {old.strip()}\n"
            f"    Now:     {new}\n"
            f"    {why}\n"
            f"    Nothing else is needed.")


def watchdog(root: Path) -> int | None:
    """The crontab watchdog: start THIS store's daemon when it is not running. Returns the LAUNCHED pid."""
    try:
        return _watchdog(root)
    except Exception as exc:
        _log_watchdog_failure(root, exc)
        raise


def _watchdog(root: Path) -> int | None:
    """`watchdog`'s work: launch THIS store's daemon when it is not running."""
    if daemon_alive(root):
        return None
    import time
    from engram import paths, release
    log = paths.private_home() / "daemon.log"
    pid = release.spawn_engram(root, "daemon", log=log).pid
    # LAUNCHED, never "started" — the daemon may still refuse a held store; its record says whether
    # it runs, and the next run asks `daemon_alive`.
    with paths.open_private_append(log) as fh:
        fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} engram watchdog: no live daemon for {root}; "
                 f"launched pid {pid} (it records itself in daemon.pid once it holds the store)\n")
    return pid


def _log_watchdog_failure(root: Path, exc: BaseException) -> None:
    """Append `<ts> engram watchdog: FAILED for <root>: <traceback>` to `<home>/daemon.log`."""
    try:
        import time
        import traceback
        from engram import paths
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).strip()
        with paths.open_private_append(paths.private_home() / "daemon.log") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} engram watchdog: FAILED for {root} — the daemon was not "
                     f"checked or launched:\n{detail}\n")
    except Exception as log_exc:         # noqa: BLE001 — the promise above: recording the failure never replaces it
        # the log is the thing that failed (or its home could not be resolved); stderr is cron mail, the only channel
        # left — and the caller still re-raises the original (`check_never_raises`: every exception, not only OSError)
        print(f"engram watchdog: could not write the daemon log ({log_exc!r}) — failure: {exc!r}", file=sys.stderr)


#: Said by `engram init` and by `engram doctor` where nothing will start the worker: one wording, and their proof's.
NO_STARTER = ("nothing on this machine starts the background worker by itself: engram uses a systemd user session "
              "or cron (`crontab`) for that, and found neither")
#: What that means and what to do about it (engram starts the worker itself where nothing else will).
NO_STARTER_REMEDY = ("`engram init` and the start of a coding session start it, and it stops when the machine "
                     "restarts; to have it start by itself, install and start cron, then run `engram init` again")
#: How `install` names the cron branch in its result: read by `engram init`, which starts the worker at once there.
CRON_METHOD = "crontab watchdog (*/5)"
#: Said by `engram init` when it has just started the worker itself.
STARTED_NOW = "started the background worker now"
#: The line an unsupervised start writes into the daemon's log (it names its own limitation).
UNSUPERVISED = ("started without a supervisor: nothing restarts it if it stops and no memory limit applies to it; "
                "the start of a coding session starts it again")


class NoStarter(RuntimeError):
    """`install` found nothing that could start the worker. A known state of a machine (a container, WSL
    without systemd), so it has its own name: the caller says it in words, and never as the error of a
    command not found.
    """


def starter(root: Path | None = None, *, run=None, read_crontab=None, unit_dir: Path | None = None) -> str | None:
    """What starts the worker by itself on this machine, as `install` left it; `None` when nothing does."""
    if os.name == "nt":
        return "the Scheduled Task" if windows_task_installed(run) else None
    if ((unit_dir or _default_unit_dir()) / "engram.service").exists():
        return "the systemd user unit"
    if any(WATCHDOG_MARKER in ln for ln in (read_crontab or _read_crontab)().splitlines()):
        return "the watchdog line in your crontab"
    return None


def start_unscheduled(root: Path) -> int | None:
    """Start the worker NOW, where nothing on this machine starts it by itself. Returns the launched pid,
    `None` when nothing was launched.
    """
    root = Path(root)
    if daemon_alive(root) or os.environ.get("ENGRAM_PERSIST", "auto") == "off":
        return None
    if starter(root) is not None or is_disposable(root):
        return None
    pid = watchdog(root)
    if pid is not None:
        import time
        from engram import paths
        with paths.open_private_append(paths.private_home() / "daemon.log") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} engram: pid {pid} {UNSUPERVISED}\n")
    return pid


def has_systemd_user() -> bool:
    """systemd user services need both the binary and a live user D-Bus session."""
    return bool(shutil.which("systemctl")) and bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))


def _read_crontab() -> str:
    if not shutil.which("crontab"):
        return ""          # no cron on this host (common beside systemd — reads it there): nothing to read
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else ""


def _write_crontab(text: str) -> None:
    subprocess.run(["crontab", "-"], input=text, text=True, encoding="utf-8", errors="replace", check=True)


def _default_unit_dir() -> Path:
    """The MACHINE-global systemd user unit directory. Indirected so a test can simulate machine scope
    without writing to the real one — a guard you cannot exercise safely is a guard nobody exercises.
    """
    return Path.home() / ".config" / "systemd" / "user"


#: Where systemd-tmpfiles reads what the box CLEANS, highest precedence first: a file name in an earlier directory masks
#: the same name in a later one (`tmpfiles.d(5)`).
TMPFILES_DIRS = (Path("/etc/tmpfiles.d"), Path("/run/tmpfiles.d"), Path("/usr/lib/tmpfiles.d"))
#: Line types that create or adjust a directory whose CONTENTS may be aged out (`tmpfiles.d(5)`).
_CLEANABLE = frozenset("dDevqQ")


def temp_roots(dirs=None) -> "set[Path]":
    """Every directory whose contents this box DELETES."""
    from engram import paths as _paths
    roots = set(_paths.temp_roots())
    chosen: dict[str, Path] = {}
    for d in (TMPFILES_DIRS if dirs is None else dirs):     # read at the call, so a test can declare a box
        try:
            names = sorted(p for p in Path(d).glob("*.conf") if p.is_file())
        except OSError as exc:
            from engram import logs as _logs
            _logs.swallowed("persist", f"listing {d}", exc, advisory=True)
            continue
        for p in names:
            chosen.setdefault(p.name, p)                # the first (highest-precedence) directory wins the name
    for p in chosen.values():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            from engram import logs as _logs
            _logs.swallowed("persist", f"reading {p}", exc, advisory=True)
            continue
        for line in text.splitlines():
            f = line.split()
            if len(f) < 2 or f[0].startswith("#"):
                continue
            kind = f[0].rstrip("!+-=~^")
            if kind not in _CLEANABLE:
                continue
            age = f[5] if len(f) > 5 else "-"
            if (age and age != "-") or kind == "D":
                roots.add(Path(f[1]))
    return roots


def is_disposable(root: Path, dirs=None) -> bool:
    """Is `root` a scratch directory that will be deleted out from under a permanent service?"""
    try:
        resolved = root.resolve()
    except OSError:
        resolved = root
    return any(resolved == d or d in resolved.parents for d in temp_roots(dirs))


class InstallResult(TypedDict):
    """What `install` did — the SAME keys from every branch."""
    method: str
    target: str
    notes: list[str]


def install(root: Path, *, systemd: bool | None = None, unit_dir: Path | None = None,
            interp: str | None = None, read_crontab=None, write_crontab=None, run=None) -> InstallResult:
    """Install persistence idempotently; return an `InstallResult`. Deps are injectable for tests, so this
    exercises the real logic without mutating the box.
    """
    if os.name == "nt":
        # Windows has no systemd and no cron: a per-user Scheduled Task runs `engram watchdog` every 5
        # minutes, exactly what the crontab line does. No admin rights; it runs as the user, windowless.
        return _install_windows_task(root, interp, run=run)
    if systemd is None:
        systemd = has_systemd_user()
    run = run or subprocess.run

    if systemd:
        machine_scope = unit_dir is None
        unit_dir = unit_dir or _default_unit_dir()
        if machine_scope and is_disposable(root):
            raise ValueError(
                f"refusing to install a machine-global service rooted at a disposable path: {root}. "
                "A permanent daemon pointed at a scratch directory is never correct. "
                "Set the store location in ~/.engram/config.toml instead."
            )
        unit_dir.mkdir(parents=True, exist_ok=True)
        path = unit_dir / "engram.service"
        path.write_text(systemd_unit(root, interp), encoding="utf-8")      # idempotent: same file
        run(["systemctl", "--user", "daemon-reload"])
        run(["systemctl", "--user", "enable", "--now", "engram.service"])
        # 🚨 systemd supervises now, so NO crontab watchdog line may stay: one left by an earlier
        # non-systemd install is a second supervisor (an old one decides liveness itself and restarts the daemon every
        # 5 minutes — 's loop). Removed only when there is one, and SAID.
        text = (read_crontab or _read_crontab)()
        old = [ln for ln in text.splitlines() if WATCHDOG_MARKER in ln]
        if old:
            (write_crontab or _write_crontab)(_with_watchdog_line(text, None))
        return InstallResult(method="systemd user unit", target=str(path), notes=[_removed_note(ln) for ln in old])

    if write_crontab is None and not shutil.which("crontab"):
        raise NoStarter(NO_STARTER)              # before anything is written: there is nothing to write it to
    text = (read_crontab or _read_crontab)()
    line = cron_line(root, interp)
    # a line that differs is replaced exactly as before — and SAID, because the user never wrote it and an
    # unexplained change to a crontab reads as tampering. `cli.cmd_init` prints `notes`.
    notes = [_replaced_note(old, line) for old in stale_watchdog_lines(root, interp, lambda: text)]
    (write_crontab or _write_crontab)(_with_watchdog_line(text, line))
    return InstallResult(method=CRON_METHOD, target="crontab", notes=notes)


# ── Windows: the watchdog as a per-user Scheduled Task ──────────────────────────────────────────

def windows_task_name() -> str:
    """One task per Windows user: task names share one namespace on the machine, so the user is in the
    name.
    """
    user = "".join(c for c in os.environ.get("USERNAME", "user") if c.isalnum() or c in "-_") or "user"
    return f"engram-watchdog-{user}"


def _windowless(interp: str) -> str:
    """`pythonw.exe` beside the interpreter: a console program started by the scheduler flashes a window
    every run.
    """
    w = Path(interp).with_name("pythonw.exe")
    return str(w) if w.exists() else interp


def windows_task_xml(root: Path, interp: str | None = None) -> str:
    """The task, in the scheduler's own format — the only way to say what `schtasks /Create` flags cannot."""
    from datetime import datetime
    from xml.sax.saxutils import escape
    exe = _windowless(_interp(interp))
    args = f'-m engram.cli --store "{Path(root).resolve()}" watchdog'
    start = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Engram: keep the background worker running (engram watchdog).</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>
      <Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments><WorkingDirectory>{escape(os.path.abspath(os.sep))}</WorkingDirectory></Exec>
  </Actions>
</Task>
"""


def _install_windows_task(root: Path, interp: str | None, *, run=None) -> InstallResult:
    import tempfile
    run = run or subprocess.run
    xml = windows_task_xml(root, interp)
    fd, tmp = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as fh:            # the scheduler reads UTF-16
            fh.write(xml)
        r = run(["schtasks", "/Create", "/TN", windows_task_name(), "/XML", tmp, "/F"],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"schtasks could not create the watchdog task: {(r.stdout or '') + (r.stderr or '')}".strip())
        run(["schtasks", "/Run", "/TN", windows_task_name()], capture_output=True, text=True, encoding="utf-8", errors="replace")   # start it now
    finally:
        os.unlink(tmp)
    return InstallResult(method="Windows Scheduled Task (every 5 min)", target=windows_task_name(), notes=[])


def windows_task_installed(run=None) -> bool | None:
    """Is this user's watchdog task registered? `None` off Windows, where the question does not apply."""
    if os.name != "nt":
        return None
    r = (run or subprocess.run)(["schtasks", "/Query", "/TN", windows_task_name()], capture_output=True, text=True)
    return r.returncode == 0


def uninstall(root: Path, *, run=None, read_crontab=None, write_crontab=None, unit_dir: Path | None = None) -> list[str]:
    """Remove whatever `install` set up to keep the daemon alive, on this OS. Returns one sentence per
    thing removed.
    """
    run = run or subprocess.run
    done: list[str] = []
    if os.name == "nt":
        if windows_task_installed(run):
            run(["schtasks", "/Delete", "/TN", windows_task_name(), "/F"], capture_output=True, text=True, encoding="utf-8", errors="replace")
            done.append(f"removed the Scheduled Task {windows_task_name()}")
        return done
    unit = (unit_dir or _default_unit_dir()) / "engram.service"
    if unit.exists():
        if shutil.which("systemctl"):
            run(["systemctl", "--user", "disable", "--now", "engram.service"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        unit.unlink()
        if shutil.which("systemctl"):
            run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        done.append(f"stopped and removed the systemd user unit {unit}")
    text = (read_crontab or _read_crontab)()
    if any(WATCHDOG_MARKER in ln for ln in text.splitlines()):
        (write_crontab or _write_crontab)(_with_watchdog_line(text, None))
        done.append("removed the engram watchdog line from your crontab")
    return done


def _with_watchdog_line(text: str, line: str | None) -> str:
    """`text` with every `WATCHDOG_MARKER` line dropped and `line` (if any) as the one left — the ONE rule
    for what an install leaves in a crontab, on every branch. The user's own lines are kept, in order.
    """
    kept = [ln for ln in text.splitlines() if WATCHDOG_MARKER not in ln]
    if line is not None:
        kept.append(line)                                                            # exactly one
    body = "\n".join(kept).strip()
    return body + "\n" if body else ""


def _removed_note(old: str) -> str:
    """What `engram init` says when a systemd install removes a watchdog line."""
    return (f"  ⚠ persistence: removed the engram watchdog line from your crontab.\n"
            f"    It was:  {old.strip()}\n"
            f"    systemd now keeps the daemon running, and a second supervisor in cron would only\n"
            f"    start it again behind systemd's back. Nothing else is needed.")


def daemon_alive(root: Path) -> bool:
    """Is THIS store's daemon running? The ONE answer: `stats`, `init` and the MCP tool all ask it here."""
    from engram import procs
    pidf = Path(root) / "daemon.pid"
    try:
        fields = [int(f) for f in pidf.read_text(encoding="utf-8").split()]
    except (OSError, ValueError):
        return False                       # silent-ok: no record, or not one a daemon wrote — not running
    if len(fields) == 1:
        return procs.pid_exists(fields[0])
    if len(fields) != 2:
        return False
    pid, started = fields
    return procs.still_running(pid, started)
