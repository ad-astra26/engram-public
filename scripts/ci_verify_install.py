#!/usr/bin/env python3
"""After the installer ran on a clean CI machine: does engram actually WORK there, as a user would meet
it?
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

WIN = os.name == "nt"
BIN = (Path(os.environ["LOCALAPPDATA"]) / "Programs" / "engram" / "bin" / "engram.exe") if WIN \
    else Path.home() / ".local" / "bin" / "engram"
# The command every step runs. One place, so the same steps can be driven against an engine that is not installed —
# the suite of the tree this script ships from runs them before a release, on a scratch store.
ENGINE = [str(BIN)]
WORKER_WAIT_S = 240      # how long the background worker may take to complete its first cycle
OFFER_WAIT_S = 180       # how long the hook may take to offer the page
POLL_S = 10              # the pause between two looks


def run(*args, stdin: str | None = None, timeout: int = 300) -> tuple[int, str]:
    p = subprocess.run([*ENGINE, *args], input=stdin, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def check(name: str, ok: bool, evidence: str) -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}\n{evidence.strip()[:2500]}\n", flush=True)
    if not ok:
        sys.exit(1)


def until(name: str, probe, seconds: int) -> str:
    end, last = time.monotonic() + seconds, ""
    while time.monotonic() < end:
        ok, last = probe()
        if ok:
            check(name, True, last)
            return last
        time.sleep(POLL_S)
    check(name, False, last)
    return last


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    check("the engine is installed where the installer puts it", BIN.exists(), str(BIN))
    code, out = run("--version")
    check("engram --version", code == 0, out)
    verify_recall()

    # The background worker, started the way this OS keeps it alive.
    started = _start_worker()
    check("the background worker was started by its supervisor", started[0], started[1])
    until("the background worker completes a cycle (doctor: capture working)",
          lambda: (lambda o: ("capture working" in o, o))(run("doctor")[1]), WORKER_WAIT_S)

    verify_offer()

    store = run("store-path")[1].strip()
    return _uninstall(Path(store))


def verify_recall() -> None:
    """The engine saves a page, finds it by its question, and its chain verifies."""
    code, out = run("save", "gotcha", "--trap", "the ci verification trap", "--tell",
                    "a clean machine is checking engram", "--fix", "read the job log")
    check("engram save", code == 0, out)
    code, out = run("ask", "ci verification trap")
    check("engram ask finds the page", code == 0 and "the-ci-verification-trap" in out, out)
    code, out = run("verify-chain")
    check("engram verify-chain", code == 0, out)


def verify_offer() -> None:
    """A hint, exactly as Claude Code asks for one. Cards are off unless the user turns them on, so this
    turns them on with the command the release notes give — the step then proves the setting and the
    hook together.
    """
    code, out = run("config-set", "advisor_cards", "true")
    check("engram config-set advisor_cards true", code == 0, out)
    hook = json.dumps({"prompt": "how do I handle the ci verification trap", "session_id": "ci-verify-0001",
                       "hook_event_name": "UserPromptSubmit", "cwd": str(Path.cwd())})
    until("a page is offered while working (the UserPromptSubmit hook names it)",
          lambda: (lambda o: ("the-ci-verification-trap" in o, o))(run("advise", "--stdin", stdin=hook)[1]), OFFER_WAIT_S)


def _start_worker() -> tuple[bool, str]:
    if WIN:
        user = "".join(c for c in os.environ.get("USERNAME", "user") if c.isalnum() or c in "-_") or "user"
        name = f"engram-watchdog-{user}"
        q = subprocess.run(["schtasks", "/Query", "/TN", name, "/V", "/FO", "LIST"], capture_output=True, text=True)
        if q.returncode != 0:
            return False, f"no Scheduled Task {name}: {q.stdout}{q.stderr}"
        r = subprocess.run(["schtasks", "/Run", "/TN", name], capture_output=True, text=True)
        return r.returncode == 0, q.stdout + r.stdout + r.stderr
    code, out = run("watchdog")             # what the crontab line / systemd unit runs
    return code == 0, out or "watchdog ran"


def _uninstall(store: Path) -> int:
    if WIN:
        script = Path("uninstall.ps1").resolve()
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                            f"Get-Content -Raw '{script}' | Invoke-Expression"], capture_output=True, text=True)
    else:
        r = subprocess.run(["sh", "uninstall.sh"], capture_output=True, text=True)
    out = r.stdout + r.stderr
    gone = not BIN.exists() and not (shutil.which("engram") or "").startswith(str(BIN.parent))
    check("uninstall removes the engine", r.returncode == 0 and gone, out)
    check("uninstall keeps the store", store.exists() and any(store.glob("**/*.md")), str(store))
    return 0


if __name__ == "__main__":
    sys.exit(main())
