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
