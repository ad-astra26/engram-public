#!/usr/bin/env python3
"""What actually works on this Windows machine? One probe, every answer with its evidence.

    python windows_probe.py                      # installs engram from the public repo into a throwaway venv
    python windows_probe.py --engram-from PATH   # ...from a checkout instead (CI)

Nothing here touches your real engram: a temporary venv, a temporary store and a temporary ENGRAM_HOME, all
removed at the end. The one exception is a test Scheduled Task named `engram-probe`, created and deleted again.
Prints a report; paste it back. Standard library only, pure ASCII (Windows PowerShell 5.1 misreads non-ASCII).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

RESULTS: list[dict] = []
PUBLIC = "git+https://github.com/ad-astra26/engram-public.git"


def record(name: str, ok: bool | None, detail: str) -> None:
    RESULTS.append({"check": name, "ok": ok, "detail": detail.strip()[-1500:]})
    mark = {True: "PASS", False: "FAIL", None: "INFO"}[ok]
    print(f"[{mark}] {name}: {detail.strip()[:300]}", flush=True)


def run(cmd, *, env=None, timeout=300, stdin=None, cwd=None):
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, input=stdin, cwd=cwd,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:
        return "timeout", f"timed out after {timeout}s: {(e.stdout or '')}{(e.stderr or '')}"
    except Exception as e:  # noqa: BLE001 - the probe reports, never dies
        return "error", f"{type(e).__name__}: {e}"


def probe_platform() -> None:
    record("platform", None, f"{platform.platform()} | python {sys.version.split()[0]} | {sys.executable}")
    pyw = Path(sys.executable).with_name("pythonw.exe")
    record("pythonw beside python", pyw.exists() if os.name == "nt" else None, str(pyw))


def probe_af_unix(tmp: Path) -> None:
    has = hasattr(socket, "AF_UNIX")
    record("socket.AF_UNIX exists", has, f"hasattr(socket, 'AF_UNIX') = {has}")
    if not has:
        return
    path = tmp / "p.sock"
    try:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        srv.listen(1)
        cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        cli.settimeout(5)
        cli.connect(str(path))
        conn, _ = srv.accept()
        cli.sendall(b"ping")
        got = conn.recv(4)
        for s in (conn, cli, srv):
            s.close()
        record("AF_UNIX bind+connect+send", got == b"ping", f"received {got!r} over {path}")
    except Exception as e:  # noqa: BLE001
        record("AF_UNIX bind+connect+send", False, f"{type(e).__name__}: {e}")


def install_engram(tmp: Path, source: str) -> Path | None:
    venv = tmp / "venv"
    code, out = run([sys.executable, "-m", "venv", str(venv)])
    if code != 0:
        record("venv", False, out)
        return None
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")
    py = bindir / ("python.exe" if os.name == "nt" else "python")
    code, out = run([str(py), "-m", "pip", "install", "--quiet", f"engram-ai-memory[secrets] @ {source}"
                     if not os.path.isdir(source) else f"{source}[secrets]"], timeout=900)
    record("pip install engram", code == 0, out or f"installed from {source}")
    return py if code == 0 else None


def engram(py: Path, env: dict, store: Path, *args, **kw):
    return run([str(py), "-m", "engram.cli", "--store", str(store), *args], env=env, **kw)


def probe_engram(py: Path, tmp: Path) -> None:
    home, store = tmp / "home", tmp / "store"
    env = {**os.environ, "ENGRAM_HOME": str(home), "ENGRAM_PERSIST": "off", "PYTHONIOENCODING": "utf-8"}
    code, out = engram(py, env, store, "init")
    record("engram init", code == 0, out)
    code, out = engram(py, env, store, "save", "gotcha", "--trap", "the windows probe trap",
                       "--tell", "a probe is running", "--fix", "read its report")
    record("engram save", code == 0, out)
    code, out = engram(py, env, store, "ask", "windows probe trap")
    record("engram ask finds it", code == 0 and "probe" in out, out)

    # The background worker, exactly as a watchdog starts it (no --max-ticks: that path skips the control socket).
    log = tmp / "daemon.out"
    with open(log, "w", encoding="utf-8") as fh:
        flags = 0x00000200 if os.name == "nt" else 0          # CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen([str(py), "-m", "engram.cli", "--store", str(store), "daemon"], env=env,
                                stdout=fh, stderr=subprocess.STDOUT, creationflags=flags)
        time.sleep(100)
        alive = proc.poll() is None
        code, out = engram(py, env, store, "doctor")
        daemon_row = next((ln for ln in out.splitlines() if "daemon" in ln and "background" not in ln[:3]), "")
        record("engram daemon stays up 100 s", alive, f"exit={proc.returncode}")
        record("doctor after 100 s of daemon", None, out)
        if alive:
            proc.terminate()
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                proc.kill()
    record("daemon output", None, log.read_text(encoding="utf-8", errors="replace")[-3000:] or "(empty)")
    lanes = sorted(p.name for p in home.rglob("*lane*"))
    record("lane state files written", bool(lanes), ", ".join(lanes) or "none")

    # The advisor: the UserPromptSubmit hook, exactly as Claude Code calls it.
    hook_in = json.dumps({"prompt": "the windows probe trap", "session_id": "probe-0001",
                          "hook_event_name": "UserPromptSubmit", "cwd": str(tmp)})
    code, out = engram(py, env, store, "advise", "--stdin", stdin=hook_in, timeout=120)
    record("advise hook (UserPromptSubmit)", code == 0, out or "(no output)")
    hooks_log = home / "hooks.log"
    if hooks_log.exists():
        record("hooks.log", None, hooks_log.read_text(encoding="utf-8", errors="replace")[-2000:])


def probe_task(tmp: Path) -> None:
    if os.name != "nt":
        record("scheduled task (user, no admin)", None, "not Windows")
        return
    pyw = Path(sys.executable).with_name("pythonw.exe")
    marker = tmp / "task-ran.txt"
    script = tmp / "task.py"
    script.write_text(f"open({str(marker)!r}, 'w').write('ok')\n", encoding="utf-8")
    code, out = run(["schtasks", "/Create", "/SC", "MINUTE", "/MO", "5", "/TN", "engram-probe",
                     "/TR", f'"{pyw}" "{script}"', "/F"])
    record("schtasks /Create as this user", code == 0, out)
    if code == 0:
        code, out = run(["schtasks", "/Run", "/TN", "engram-probe"])
        for _ in range(30):
            if marker.exists():
                break
            time.sleep(1)
        _, q = run(["schtasks", "/Query", "/TN", "engram-probe", "/V", "/FO", "LIST"])
        keep = [ln for ln in q.splitlines() if ln.split(":")[0].strip() in
                ("Status", "Last Result", "Logon Mode", "Run As User", "Last Run Time")]
        record("the task ran (windowless pythonw)", marker.exists(), out + "\n" + "\n".join(keep))
        run(["schtasks", "/Delete", "/TN", "engram-probe", "/F"])


def probe_powershell() -> None:
    if os.name != "nt":
        return
    script = ("$s = irm https://engram.is/install.ps1; "
              "'type=' + $s.GetType().FullName; "
              "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseInput([string]$s, [ref]$null, [ref]$e); "
              "'parse_errors=' + $e.Count; if ($e.Count) { $e | Select-Object -First 3 | ForEach-Object { $_.Message } }")
    for shell in ("powershell", "pwsh"):
        if not shutil.which(shell):
            record(f"{shell}: irm install.ps1 parses", None, "not installed")
            continue
        code, out = run([shell, "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString(); " + script])
        record(f"{shell}: irm install.ps1 parses", code == 0 and "parse_errors=0" in out, out)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):              # a cp1252 console cannot print engram's output
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--engram-from", default=PUBLIC)
    ap.add_argument("--report", default="windows_probe_report.json")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="engram-probe-"))
    try:
        for step in (probe_platform, lambda: probe_af_unix(tmp), probe_powershell, lambda: probe_task(tmp)):
            try:
                step()
            except Exception:  # noqa: BLE001
                record("probe step crashed", False, traceback.format_exc())
        py = install_engram(tmp, a.engram_from)
        if py:
            try:
                probe_engram(py, tmp)
            except Exception:  # noqa: BLE001
                record("engram probe crashed", False, traceback.format_exc())
    finally:
        Path(a.report).write_text(json.dumps(RESULTS, indent=2), encoding="utf-8")
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [r["check"] for r in RESULTS if r["ok"] is False]
    print(f"\n== {len(failed)} failed: {', '.join(failed) or 'none'} | full report: {Path(a.report).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
