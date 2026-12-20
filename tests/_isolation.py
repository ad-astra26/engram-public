"""The ONE home of the isolation every engram test runs under — the private suite and the PUBLIC one
alike.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_machine_home(tmp_path, monkeypatch):
    """Move HOME under tmp for EVERY test, and clear `ENGRAM_HOME`."""
    monkeypatch.delenv("ENGRAM_HOME", raising=False)
    for _host_var in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
                      "CLAUDE_PID"):
        monkeypatch.delenv(_host_var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    # a save with no daemon starts a DETACHED drain; in the suite that would be a background process per save.
    # The queue is drained explicitly (`pending.drain`) where a test needs it, and the kick's own test turns this on.
    monkeypatch.setenv("ENGRAM_DERIVE_KICK", "off")

