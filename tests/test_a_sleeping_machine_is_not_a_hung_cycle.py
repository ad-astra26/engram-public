"""A cycle in flight when the machine sleeps is not a hung cycle — and a real hang is still killed."""
from __future__ import annotations

import subprocess
import sys

import pytest

from engram import lanes, procs


@pytest.fixture
def cycle(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    lanes._AWAKE.clear()
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(lanes.time, "time", lambda: clock["t"])
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    lanes.record_start(lanes.FAST, child.pid)
    yield clock, child
    child.kill()
    child.wait(10)


def _tick(clock, seconds: float, step: float = 1.0) -> bool:
    """Advance the clock in `step`s, running the backstop at each; True if it killed the cycle."""
    t = 0.0
    while t < seconds:
        clock["t"] += step
        t += step
        if lanes.reap_overdue(lanes.FAST):
            return True
    return False


def test_a_night_asleep_mid_cycle_is_not_counted_as_running(cycle):
    clock, child = cycle
    assert not _tick(clock, 60)
    clock["t"] += 8 * 3600                                      # the lid closed overnight
    assert not _tick(clock, 60), "the night was counted as running time and the cycle was killed on waking"
    assert child.poll() is None and procs.pid_exists(child.pid)


def test_a_real_hang_is_still_killed_at_its_ceiling(cycle):
    clock, child = cycle
    assert _tick(clock, lanes.ceiling_s(lanes.FAST) + 10), "a cycle that ran past its ceiling while AWAKE was not killed"
    child.wait(10)
    assert "exceeded" in (lanes._read_lane(lanes.FAST).get("last_error") or "")


def test_a_suspended_gap_is_never_running_time():
    assert lanes.awake_step(0.0, 5.0) == 5.0
    assert lanes.awake_step(0.0, lanes.SUSPEND_GAP_S + 1) == 0.0
    assert lanes.awake_step(10.0, 5.0) == 0.0                   # a clock set back is not negative running time


def test_the_daemon_waiting_on_its_own_cycle_does_not_count_sleep_either(tmp_path, monkeypatch):
    """The other kill path: the daemon waiting on a cycle it started. A long jump between two waits is
    sleep; the cycle finishes on its own instead of being killed on waking.
    """
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(lanes, "cycle_argv", lambda lane, root: [sys.executable, "-c", "import time; time.sleep(3)"])
    monkeypatch.setattr(lanes, "_CHILD_POLL_S", 0.5)
    clock, real = {"jumped": False, "reads": 0}, lanes.time.time

    def fake_time():
        # After the cycle started, the 2nd reading of the clock is 10 h later — the machine slept BETWEEN two checks of
        # the wait loop, far past the 900 s ceiling on the wall clock. (A jump on the 1st reading would land before the
        # loop's own starting point and prove nothing: that is how the first version of this test passed a sabotage.)
        if lanes._read_lane(lanes.FAST).get("running_since"):
            clock["reads"] += 1
            if clock["reads"] >= 2:
                clock["jumped"] = True
        return real() + (10 * 3600 if clock["jumped"] else 0)
    monkeypatch.setattr(lanes.time, "time", fake_time)
    out = lanes.run_cycle_fresh(lanes.FAST, tmp_path / "store")
    assert clock["jumped"], "the fake suspend never happened — this proof would be vacuous"
    assert out.get("rc") == 0 and not out.get("error"), out


def test_after_a_night_asleep_a_watched_cycle_reads_running_not_stalled(cycle):
    """Health agrees with the backstop: the daemon kept checking after waking, so the cycle is running, not
    stalled.
    """
    from engram import config
    clock, _child = cycle
    assert not _tick(clock, 60)
    clock["t"] += 8 * 3600
    assert not _tick(clock, 60)                                 # the daemon checks again on waking
    state = lanes.derive_state(lanes.FAST, config.Config())["state"]
    assert state == "running", state
