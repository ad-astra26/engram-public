"""The ONE home of the isolation every engram test runs under — the private suite and the PUBLIC one
alike.
"""
from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _isolate_machine_home(tmp_path, monkeypatch):
    """Move HOME under tmp for EVERY test, and clear `ENGRAM_HOME`."""
    home_before = os.environ.get("HOME")           # what a test that removes this isolation ends up on
    monkeypatch.delenv("ENGRAM_HOME", raising=False)
    for _host_var in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
                      "CLAUDE_PID"):
        monkeypatch.delenv(_host_var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    # a save with no daemon starts a DETACHED drain; in the suite that would be a background process per save.
    # The queue is drained explicitly (`pending.drain`) where a test needs it, and the kick's own test turns this on.
    monkeypatch.setenv("ENGRAM_DERIVE_KICK", "off")
    yield
    if os.environ.get("HOME") == home_before:
        pytest.fail("this test ended with the suite's isolation of HOME removed: `monkeypatch.undo()` reverts "
                    "EVERY patch of the test, the isolation included, so whatever ran after it could write into the "
                    "real home. To drop one patch of your own, scope it — `with monkeypatch.context() as m:` — or set "
                    "the original back with `monkeypatch.setattr`.", pytrace=False)

