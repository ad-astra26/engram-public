"""An update stops the background worker by ASKING it, so nothing is cut off mid-work."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from engram import cli, control


@pytest.fixture
def daemon(monkeypatch):
    # A SHORT home: a Unix socket's path is capped near 108 bytes, and the test's own temp path is already long.
    d = Path(tempfile.mkdtemp(prefix="eupd", dir="/tmp" if os.path.isdir("/tmp") else None))
    monkeypatch.setenv("ENGRAM_HOME", str(d / "h"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    store = d / "s"
    assert cli.main(["--store", str(store), "init"]) == 0
    pkg = str(Path(__import__("engram").__file__).resolve().parents[1])
    proc = subprocess.Popen([sys.executable, "-m", "engram.cli", "--store", str(store), "daemon"],
                            env={**os.environ, "PYTHONPATH": pkg}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    end = time.monotonic() + 60
    while time.monotonic() < end and not control.is_listening(store, timeout=1.0):
        if proc.poll() is not None:
            pytest.fail(f"the daemon exited ({proc.returncode}): {proc.stderr.read().decode(errors='replace')[-2000:]}")
        time.sleep(0.5)
    assert control.is_listening(store, timeout=2.0), "the daemon never answered on its control channel"
    yield store, proc
    if proc.poll() is None:
        proc.kill()
    proc.wait(30)
    _end_what_names(d)
    shutil.rmtree(d, ignore_errors=True)


def _end_what_names(folder: Path) -> None:
    """The worker starts its advisor detached, so that it outlives whoever asked for it: stopping the
    worker does not stop it, and an advisor that had not yet recorded itself is passed over by the
    update's own stop. So this test ends every process whose command line names its folder. Read from
    `/proc`; where there is none, nothing is found.
    """
    needle = os.fsencode(str(folder))
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            if needle in (entry / "cmdline").read_bytes() and int(entry.name) != os.getpid():
                os.kill(int(entry.name), signal.SIGKILL)
        except OSError:
            continue                                    # it ended while being looked at


def test_the_update_asks_the_worker_to_exit_and_it_does(daemon):
    store, proc = daemon
    said = cli._stop_engram_processes(store, grace_s=30.0)
    assert any("stopped the background worker cleanly" in s for s in said), said
    assert proc.wait(30) == 0, "the worker did not leave through its clean exit"
