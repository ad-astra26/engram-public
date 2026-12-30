"""The advisor as its OWN supervised process."""
from __future__ import annotations

from engram import portable as _portable
import json
import os
import signal
import socket

from engram import localsock
import sys
import threading
from pathlib import Path

#: One line of JSON in, one line of JSON out. Deliberately not the control protocol: this socket
#: serves ONE operation on a latency path, and sharing a multiplexed protocol with the daemon's
#: maintenance ops is what put an advise call behind a 900-second reindex in the first place.
ENCODING = "utf-8"

CLIENT_TIMEOUT_S = 5.0

#: How long a HEALTH probe waits for a pong. Deliberately short and NOT `CLIENT_TIMEOUT_S`:
#: this asks *"are you accepting?"*, not *"do the work"*, and a wedged advisor must be declared dead
#: quickly enough that the daemon can replace it within one lane cycle.
HEALTH_TIMEOUT_S = 1.0

SERVER_ENV = "ENGRAM_ADVISOR_SERVER"

#: How long a replaced server is given after `SIGTERM` before `SIGKILL`, and again to disappear after it.
#: Short on purpose: it is being replaced BECAUSE it does not answer, and the hook that reported it is waiting.
STOP_GRACE_S = 2.0


def socket_path(root: Path) -> Path:
    """`~/.engram/run/<store-hash>-advisor.sock` — beside the control socket, never inside the store."""
    from engram import control

    return control.socket_path(root).with_name(control.socket_path(root).stem + "-advisor.sock")


def pid_path(root: Path) -> Path:
    """Where a server records WHO it is — `"<pid> <started>"`, beside its socket."""
    return socket_path(root).with_suffix(".pid")


def lock_path(root: Path) -> Path:
    """The STARTUP lock: held from a starting server's probe until its pid file is written, so two servers
    starting together take turns instead of one unlinking the other's fresh socket.
    """
    return socket_path(root).with_suffix(".lock")


def _stop_previous(root: Path) -> int | None:
    """STOP the server recorded beside this socket, before its address is taken. Returns its pid, or `None`
    when there was nobody to stop.
    """
    import time

    from engram import procs

    try:
        pid_s, started_s = pid_path(root).read_text(encoding="utf-8").split()
        pid, started = int(pid_s), int(started_s)
    except (OSError, ValueError):
        return None                                # silent-ok: no record, or not one we wrote — nobody to stop
    if pid == os.getpid() or not procs.still_running(pid, started):
        return None
    how = "it had already gone"
    for sig, name in ((signal.SIGTERM, "SIGTERM"), (_portable.SIGKILL, "SIGKILL")):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            break                                  # silent-ok: it exited between the check and the signal
        except PermissionError as exc:
            from engram import logs as _logs
            _logs.swallowed("advisor-server", f"stopping the previous advisor pid {pid}", exc, advisory=False)
            return None
        how = name
        end = time.monotonic() + STOP_GRACE_S
        while time.monotonic() < end and procs.still_running(pid, started):
            time.sleep(0.05)
        if not procs.still_running(pid, started):
            break
    from engram import logs as _logs
    _logs.get("advisor-server").error(
        "stopped the previous advisor pid %s (%s) — it did not answer, and this server is taking its address",
        pid, how)
    return pid


def is_listening(root: Path) -> bool:
    """Is a live advisor bound to this store's socket? A **probe**, never a `stat`."""
    path = socket_path(root)
    if not path.exists():
        return False
    try:
        probe = localsock.connect(path, HEALTH_TIMEOUT_S)   # a Unix socket, or the Windows channel
    except OSError:
        return False                               # nobody home
    try:
        probe.sendall((json.dumps({"health": 1}) + "\n").encode(ENCODING))
        return bool(probe.recv(4096).strip())
    except OSError:
        return False                               # nobody home, or nobody answering
    finally:
        try:
            probe.close()
        except OSError:
            pass                                   # silent-ok: closing a probe tells nobody anything


def spawn(root: Path) -> int | None:
    """Start an advisor for `root`, unless one is already listening. **The only spawn in the tree.**"""
    # ⚖️ it RETURNS what it did. A caller that cannot tell "started one" from "one was
    # already there" cannot log the truth — and `control._op_advisor_down` was announcing a restart
    # on every call because this told it nothing.
    if is_listening(root):
        return None
    # the ONE way to start a detached engram process — from `/`, on the `current` link when on a release.
    from engram import release as _release
    return _release.spawn_engram(root, "advisor-serve").pid


# ── the SERVER half ───────────────────────────────────────────────────────────────────────────────

def _handle(conn: socket.socket, root: Path) -> None:
    """One request. Never raises out: a crash here must not take the server down for the next call."""
    try:
        conn.settimeout(CLIENT_TIMEOUT_S)
        chunks = []
        while True:
            b = conn.recv(65536)
            if not b:
                break
            chunks.append(b)
            if b.endswith(b"\n"):
                break
        req = json.loads(b"".join(chunks).decode(ENCODING) or "{}")

        if req.get("health"):
            from engram import release as _release
            conn.sendall((json.dumps({"ok": True, "pong": os.getpid(), "release": _release.running()}) + "\n")
                         .encode(ENCODING))
            return

        out: list[str] = []
        from engram import cli as _cli

        # the SESSION comes in the request, opened by the hook client through the door. This process
        # is the daemon's child and no session's, so it never resolves a host id and never binds: a request that
        # names no session answers for none (`""`), never for the daemon.
        code = _cli.cmd_advise(root, req.get("terminal"), True, None,
                               checkpoint=req.get("checkpoint"), project=req.get("project"),
                               emit=out.append, payload=req.get("payload"),
                               session_id=str(req.get("session") or ""))
        reply = {"ok": True, "exit": code, "stdout": "\n".join(out)}
    except Exception as exc:                       # noqa: BLE001
        # 🔑 The FAULT travels to the caller, which is what lets the hook declare it rather than
        # guess. A server that answered "" on an error would be indistinguishable from a correct
        # silence: not having run must never look like having rightly said nothing.
        reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            from engram import logs as _logs
            _logs.swallowed("advisor-server", "serving an advise request", exc, advisory=False)
        except Exception:                          # silent-ok: logging must not break the reply
            pass
    try:
        conn.sendall((json.dumps(reply) + "\n").encode(ENCODING))
    except OSError:
        pass                                       # silent-ok: the client hung up; nothing to tell
    finally:
        try:
            conn.close()
        except OSError:
            pass


#: Set on the re-executed image, naming the release it re-executed FOR. A process still stale on that same target (its
#: `PYTHONPATH` does not follow `current`) stops instead of re-executing on every request.
REEXEC_ENV = "ENGRAM_ADVISOR_REEXEC_FOR"


def _decline_stale(conn: socket.socket) -> None:
    """Answer one request with `stale` — an expected handover, never an outage — and close it."""
    from engram import release as _release
    try:
        conn.settimeout(CLIENT_TIMEOUT_S)
        conn.recv(65536)                           # the request is not served; drain what was sent
        conn.sendall((json.dumps({"ok": False, "stale": True, "error": "stale-release",
                                  "release": _release.running()}) + "\n").encode(ENCODING))
    except OSError:
        pass                                       # silent-ok: the client hung up; it answers in-process anyway
    finally:
        try:
            conn.close()
        except OSError:
            pass                                   # silent-ok: nothing left to close


def _reexec(root: Path) -> None:
    """Become `advisor-serve` again, re-importing through `releases/current` — the same pid, the new
    release.
    """
    from engram import logs as _logs
    from engram import release as _release
    cur = _release.current()
    target = os.path.realpath(cur) if cur else ""
    if os.environ.get(REEXEC_ENV) == target:
        _logs.get("advisor-server").error(
            "still on an old release after re-executing for %s — PYTHONPATH does not follow `current`; stopping", target)
        return
    os.environ[REEXEC_ENV] = target
    os.environ.pop(SERVER_ENV, None)
    _logs.get("advisor-server").warning("the release moved to %s — re-executing on it", os.path.basename(target))
    os.execv(sys.executable, [sys.executable, "-m", "engram.cli", "--store", str(root), "advisor-serve"])


#: How long `serve` waits for a connection before it looks whether it was asked to stop.
STOP_CHECK_S = 1.0


def serve(root: Path) -> int:
    """Run the advisor server until killed. `engram advisor-serve`."""
    from engram import chain as _chain
    from engram import procs

    stopping = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    path = socket_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    # STARTUP IS SERIALISED. From the probe until this server has recorded who it is, no other starter
    # may run the same steps: a second one would read the pid file before it is written and unlink this socket.
    with open(lock_path(root), "a+", encoding="utf-8") as lf:
        _chain._lock(lf)
        try:
            if is_listening(root):
                print(f"engram advisor-serve: another server is already listening on {path}", file=sys.stderr)
                return 3                           # a precondition is missing; nothing was done
            _stop_previous(root)                   # nobody answers — stop whoever held the address
            path.unlink(missing_ok=True)           # nobody home now — the file is a corpse

            os.environ[SERVER_ENV] = "1"  # no request handled here may re-enter the socket
            try:
                server = localsock.listen(path, 16)    # 0600 Unix socket, or the authenticated Windows channel
            except OSError as exc:
                from engram import logs as _logs
                _logs.get("advisor-server").error("cannot listen on %s — %s", path, exc)
                print(f"engram advisor-serve: cannot listen on {path} — {exc}", file=sys.stderr)
                return 3                           # a precondition is missing; nothing was done
            pid_path(root).write_text(f"{os.getpid()} {procs.started_at(os.getpid())}", encoding="utf-8")
        finally:
            _chain._unlock(lf)
    print(f"engram advisor-serve: listening on {path}", file=sys.stderr)

    from engram import release as _release
    restart = False
    server.settimeout(STOP_CHECK_S)
    try:
        while not stopping.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue                           # silent-ok: nobody called in this wait — look again for a stop
            if _release.stale():
                _decline_stale(conn)
                restart = True
                break
            threading.Thread(target=_handle, args=(conn, root), daemon=True).start()
    finally:
        server.close()
        # REMOVE ONLY WHAT IS STILL OURS. This unlinked whatever stood at the path, so a replaced server
        # exiting cleanly would have deleted its SUCCESSOR's socket.
        try:
            if server.owns(path):                  # the listener's own test: inode or endpoint text
                path.unlink(missing_ok=True)
            if pid_path(root).read_text(encoding="utf-8").split()[:1] == [str(os.getpid())]:
                pid_path(root).unlink(missing_ok=True)
        except OSError:
            pass                                   # silent-ok: already gone — there is nothing of ours left to remove
    if restart:
        _reexec(root)
    return 0


# ── the CLIENT half ───────────────────────────────────────────────────────────────────────────────

def ask(root: Path, payload: str, *, project: str | None = None,
        checkpoint: str | None = None, terminal: str | None = None, session: str = "") -> "dict | None":
    """Ask the advisor process. `None` means UNREACHABLE — which the caller must DECLARE, not absorb."""
    path = socket_path(root)
    if not path.exists():
        return None
    try:
        with localsock.connect(path, CLIENT_TIMEOUT_S) as s:
            s.sendall((json.dumps({"payload": payload, "project": project, "checkpoint": checkpoint,
                                   "terminal": terminal, "session": session}) + "\n")
                      .encode(ENCODING))
            buf = []
            while True:
                b = s.recv(65536)
                if not b:
                    break
                buf.append(b)
                if b.endswith(b"\n"):
                    break
        return json.loads(b"".join(buf).decode(ENCODING) or "{}")
    except (OSError, ValueError):
        return None


def report_unreachable(root: Path, reason: str) -> bool:
    """Tell the DAEMON its advisor is unreachable, so it can heal or declare FATAL."""
    try:
        from engram import control

        return control.call(root, "advisor-down", {"reason": reason}) is not None
    except Exception:                              # silent-ok: the caller reports either outcome
        return False
