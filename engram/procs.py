"""Process ancestry — the ONLY module in Engram that reads the OS process table."""
from __future__ import annotations

import os
from pathlib import Path

MAX_ANCESTRY_HOPS = 16


def memory_mb() -> "tuple[int | None, int | None]":
    """THIS process's resident memory — `(now, the highest it has been)`, whole MB. `None` is a figure this
    system does not give without a dependency; nothing is estimated.
    """
    import re
    try:
        text = Path("/proc/self/status").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""                        # silent-ok: no /proc (not Linux) — `resource` answers below
    found = {k: int(v) // 1024 for k, v in re.findall(r"^(VmRSS|VmHWM):\s+(\d+) kB", text, re.M)}
    if "VmHWM" in found:
        return found.get("VmRSS"), found["VmHWM"]
    try:
        import resource
    except ImportError:
        return None, None                # silent-ok: Windows has no `resource`; the record carries no figure
    import sys
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return None, int(peak // ((1 << 20) if sys.platform == "darwin" else (1 << 10)))


#: Where Linux says which control group this process is in, and where the groups live (cgroup v2). Named, so a test
#: reads a tree of its own.
_CGROUP_OF_SELF = Path("/proc/self/cgroup")
_CGROUP_ROOT = Path("/sys/fs/cgroup")


def memory_cap_mb() -> "int | None":
    """The most memory the system lets THIS process's control group hold, whole MB: the tightest
    `memory.max` from its own group up to the root, which is where the kernel applies it — for a lane
    cycle, the cap of the service it runs in. `None`: no group sets one, or the system has no such
    groups (not Linux, or cgroup v1).
    """
    try:
        own = next(ln.split("::", 1)[1].strip() for ln in _CGROUP_OF_SELF.read_text(encoding="utf-8").splitlines()
                   if ln.startswith("0::"))
    except (OSError, StopIteration):
        return None                      # silent-ok: no cgroup v2 here — there is no cap of this kind to report
    caps, node = [], _CGROUP_ROOT
    for part in ["", *(p for p in own.split("/") if p and p != "..")]:
        node = node / part if part else node
        try:
            raw = (node / "memory.max").read_text(encoding="utf-8").strip()
        except OSError:                  # silent-ok: a group with no such file sets no cap
            continue
        if raw.isdigit():
            caps.append(int(raw))
    return min(caps) // (1 << 20) if caps else None


def _fields_after_comm(pid: int) -> list[str] | None:
    """The whitespace-split fields of `/proc/<pid>/stat` AFTER `comm`, or `None` if unreadable."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None                      # no /proc (not Linux), or the process died mid-read
    close = raw.rfind(")")
    if close < 0:
        return None
    return raw[close + 2:].split()


def _field(pid: int, n: int) -> int | None:
    """Field `n` of `/proc/<pid>/stat` (1-indexed, as `proc(5)` numbers them) as an int."""
    fields = _fields_after_comm(pid)
    if fields is None or len(fields) <= n - 3:
        return None
    try:
        return int(fields[n - 3])
    except ValueError:
        return None


def parent_of(pid: int) -> int | None:
    """The parent pid — `/proc/<pid>/stat` field 4. `None` when it cannot be read."""
    return _field(pid, 4)


def state(pid: int) -> str | None:
    """The process STATE letter — `/proc/<pid>/stat` field 3 (`R`, `S`, `T` stopped, `Z` zombie…). `None`
    if unreadable.
    """
    if os.name == "nt":
        info = _win_process(pid)
        return None if info is None else ("R" if info[0] else "Z")   # an exited process is never running again
    fields = _fields_after_comm(pid)
    if fields:
        return fields[0]
    return _ps_state(pid)                 # no `/proc` (macOS, the BSDs): a zombie there read as running


def _ps_state(pid: int) -> str | None:
    """No `/proc` and not Windows: the state letter from `ps -o stat=` (`Z` zombie, `R`, `S`…), or `None`
    if no such process. Without it every exited-but-unreaped process read as running on macOS, and
    `engram update` waited out its whole grace for a worker that had already exited cleanly.
    """
    if pid <= 0:
        return None
    import subprocess
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None                       # silent-ok: no `ps` — the caller reads None as unknown, as before
    return out[:1] or None


def started_at(pid: int) -> int | None:
    """The process start time in clock ticks since boot — `/proc/<pid>/stat` field 22."""
    if os.name == "nt":
        info = _win_process(pid)
        return None if info is None else info[1]
    ticks = _field(pid, 22)
    return ticks if ticks is not None or os.path.isdir("/proc") else _ps_start(pid)


def _ps_start(pid: int) -> int | None:
    """No `/proc` and not Windows (macOS, the BSDs): the start time from `ps -o lstart=`, in seconds since
    the epoch. Coarser than clock ticks and still the property that matters — a recycled pid has a
    different start.
    """
    if pid <= 0:
        return None
    import subprocess
    import time
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                             env={**os.environ, "LC_ALL": "C"}).stdout.strip()
        return int(time.mktime(time.strptime(" ".join(out.split()), "%a %b %d %H:%M:%S %Y"))) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None                       # silent-ok: no such process, or no `ps` — the caller reads None as unknown


def _win_process(pid: int) -> "tuple[bool, int | None] | None":
    """Windows: `(still running, creation time)` for `pid`, from the kernel — or `None` if no such process."""
    if pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return (True, None) if ctypes.get_last_error() == 5 else None    # 5 = ACCESS_DENIED: it exists, not ours
    try:
        code = wintypes.DWORD()
        running = bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
        created, exited, kern, user = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kern),
                                   ctypes.byref(user)):
            return running, None
        return running, (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        k32.CloseHandle(h)


def pid_exists(pid: int) -> bool:
    """Does a process with this pid exist — ANY process, ours or not? The ONE answer."""
    if os.name == "nt":
        info = _win_process(pid)
        return info is not None and info[0]
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                      # silent-ok: it exists; we simply may not signal it
    except OverflowError:
        return False                     # silent-ok: a pid beyond the C int range cannot name a live process
    return True


def owner_alive(pid: int, started: int) -> bool:
    """Is the process that owned a session still the SAME process? `(pid, started)`, never the pid alone."""
    return started_at(pid) == started


def still_running(pid: int, started: int) -> bool:
    """Is the recorded `(pid, started)` still THAT process, and not a zombie? The one answer for a record
    we wrote.
    """
    return owner_alive(pid, started) and state(pid) != "Z"


def ancestry(pid: int | None = None) -> list[tuple[int, int]]:
    """`(pid, started_at)` for this process and each ancestor, **NEAREST FIRST**."""
    out: list[tuple[int, int]] = []
    current = os.getpid() if pid is None else pid
    for _ in range(MAX_ANCESTRY_HOPS):
        if current <= 1:
            break
        started = started_at(current)
        if started is not None:
            out.append((current, started))
        parent = parent_of(current)
        if parent is None:
            break
        current = parent
    return out
