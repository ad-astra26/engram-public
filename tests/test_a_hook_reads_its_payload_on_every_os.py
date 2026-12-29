"""A hook's payload, sent to `engram` through a pipe, is read on every OS — and a pipe nobody writes to
never holds the command.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import engram as engram_pkg

A_LATER_COMMAND = "a-hook-command-of-a-later-plugin"


def _engram() -> list[str]:
    """The `engram` entry point of the interpreter running these tests — the code under test."""
    return [sys.executable, "-c", "import sys; from engram.fastpath import main; sys.exit(main())", A_LATER_COMMAND]


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ENGRAM_")}
    env.update({"HOME": str(home), "USERPROFILE": str(home), "ENGRAM_HOME": str(home / ".engram"),
                "ENGRAM_PERSIST": "off", "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": str(Path(engram_pkg.__file__).resolve().parents[1])})
    return env


def _payload(extra_bytes: int = 0) -> str:
    return json.dumps({"hook_event_name": "PreToolUse", "session_id": "s-1", "tool_name": "Write",
                       "tool_input": {"file_path": "notes.txt", "content": "ž" * (extra_bytes // 2)}})


@pytest.mark.parametrize("extra_bytes", [0, 2_000_000], ids=["a-small-payload", "a-payload-of-2-MB"])
def test_a_payload_sent_through_a_pipe_is_read(tmp_path, extra_bytes):
    """The large one is a file a tool is about to write: more than a pipe holds at once, so it is read only
    if the reader keeps reading while the terminal keeps writing.
    """
    home = tmp_path / "home"
    home.mkdir()
    out = subprocess.run(_engram(), input=_payload(extra_bytes).encode("utf-8"), capture_output=True, env=_env(home),
                         timeout=120)
    assert out.returncode == 0, ("the hook's payload was not read: the call was taken for a person's typing "
                                 f"(exit {out.returncode})\n{out.stderr.decode('utf-8', 'replace')[-500:]}")
    log = home / ".engram" / "hooks.log"
    assert log.exists() and "PreToolUse" in log.read_text(encoding="utf-8"), "the event the payload names is not in the log"


def test_a_pipe_nobody_writes_to_never_holds_the_command(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    child = subprocess.Popen(_engram(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=_env(home))
    try:
        try:
            code = child.wait(timeout=60)              # the pipe stays OPEN and empty the whole time
        except subprocess.TimeoutExpired:
            pytest.fail("the command waited on a pipe that nobody writes to")
        assert code == 2, f"with no payload the call is a usage error (2), got {code}"
    finally:
        child.kill()
        child.communicate()
