"""A process engram recorded is alive while it runs and dead once it has exited — on every OS."""
from __future__ import annotations

import subprocess
import sys
import time

from engram import procs


def test_a_running_child_is_alive_and_a_killed_one_is_not():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        started = procs.started_at(child.pid)
        assert started is not None, "no start time for a process we just started — identity cannot be checked"
        assert procs.pid_exists(child.pid) and procs.still_running(child.pid, started)
        assert procs.started_at(child.pid) == started, "a start time that changes cannot identify a process"
    finally:
        child.kill()
        child.wait(10)
    for _ in range(50):
        if not procs.still_running(child.pid, started):
            break
        time.sleep(0.1)
    assert not procs.still_running(child.pid, started), "a killed process still reads as running"


def test_our_own_record_does_not_match_another_start_time():
    me = __import__("os").getpid()
    started = procs.started_at(me)
    assert started is not None and procs.still_running(me, started)
    assert not procs.still_running(me, started + 1), "a different start time was accepted as the same process"


def _zombie():
    """A child that has exited and that nobody has reaped yet: it keeps its pid and its start time."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    started = procs.started_at(child.pid)
    child.kill()
    time.sleep(1.0)                                     # exited, NOT waited on: a zombie until we reap it
    return child, started


def test_an_exited_child_nobody_reaped_is_not_running():
    """macOS read every zombie as running: its state came only from `/proc`. `engram update` then waited
    out its whole grace for a worker that had already exited cleanly, and reported it as one that "did
    not answer".
    """
    child, started = _zombie()
    try:
        assert not procs.still_running(child.pid, started), "an exited, unreaped process reads as running"
    finally:
        child.wait(10)


def test_without_proc_the_state_still_comes_from_the_system(monkeypatch):
    """The macOS / BSD path, run on any POSIX: with no `/proc` to read, the state is asked of `ps`."""
    if procs.os.name == "nt":
        return
    child, started = _zombie()
    try:
        monkeypatch.setattr(procs, "_fields_after_comm", lambda pid: None)
        assert procs.state(child.pid) == "Z" and not procs.still_running(child.pid, started)
    finally:
        child.wait(10)
