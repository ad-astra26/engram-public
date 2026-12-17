"""The daemon's control API — ask the running daemon to do something NOW."""
from __future__ import annotations

import json
import os
import socket

from engram import localsock
from pathlib import Path
from typing import Callable

SUN_PATH_MAX = 100          # conservative of the 108: leave room for the longest name we compose


def socket_path(root: Path) -> Path:
    """Where this store's control socket lives — in the PRIVATE HOME, not in the store."""
    import hashlib

    from engram.paths import private_home_path
    key = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]
    return private_home_path() / "run" / f"{key}.sock"


def is_listening(root: Path, timeout: float = 0.25) -> bool:
    """Is a daemon ACTUALLY answering on the control socket?"""
    if not socket_path(root).exists():
        return False
    reply = call(root, "ops", timeout=timeout)
    return bool(reply and reply.get("ok"))


def sidecar_path(root: Path) -> Path:
    """The file recording WHICH store a socket belongs to."""
    return socket_path(root).with_suffix(".store")


def sweep_run_dir(root: Path) -> int:
    """Remove control sockets whose STORE no longer exists. Returns how many were removed."""
    removed = 0
    run_dir = socket_path(root).parent
    if not run_dir.exists():
        return 0
    for sock in run_dir.glob("*.sock"):
        sidecar = sock.with_suffix(".store")
        if not sidecar.exists():
            continue                               # unidentifiable — never deleted on a guess
        try:
            owner = Path(sidecar.read_text(encoding="utf-8").strip())
        except OSError:
            continue
        if owner.exists():
            continue                               # the store is still there; a down daemon will rebind
        sock.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        removed += 1
    return removed


def unavailable_reason(root: Path) -> str | None:
    """Why the control API cannot work here, or None if it can. Surfaced by `engram stats`, because an
    accelerator that is quietly absent is indistinguishable from one that is present and idle.
    """
    if (why := localsock.unavailable_reason()):
        return why
    path = socket_path(root)
    if not localsock.tcp_mode() and len(str(path).encode()) > SUN_PATH_MAX:
        return (f"the control socket path is {len(str(path).encode())} bytes, over the "
                f"~{SUN_PATH_MAX}-byte AF_UNIX limit — set $ENGRAM_HOME to a shorter directory")
    return None

#: How long a client waits for the daemon. Deliberately short: every caller is on a path where the
#: daemon is an optimisation, so a wedged daemon must cost the caller milliseconds, not a hang.
CLIENT_TIMEOUT_S = 2.0

#: Ops that take tens of seconds. They are acknowledged immediately and run by the daemon loop, so a
#: `tick` request never blocks the socket for other callers (see the module docstring).
SLOW_OPS = {"tick", "reindex", "shutdown"}

#: Ops answered INLINE (the caller needs the result) that the main loop must ALSO be told about.
#: `config-reload` is the case: the reply carries the values now in force, and the loop has to break
#: out of a cadence wait it may be minutes into. Neither half alone is the feature.
WAKE_OPS = {"config-reload"}


# ── the registry ─────────────────────────────────────────────────────────────────────────────────
#: name -> (handler, one-line help). `handler(root, args) -> jsonable`.
OPS: dict[str, tuple[Callable[[Path, dict], object], str]] = {}


def op(name: str, help: str) -> Callable:
    """Register a daemon op. The help string is served by the `ops` op, so a client discovers the surface
    at runtime instead of reading our source.
    """
    def register(fn):
        OPS[name] = (fn, help)
        return fn
    return register


@op("ops", "list every operation this daemon exposes, with its help")
def _op_ops(root: Path, args: dict) -> object:
    return {name: help for name, (_fn, help) in sorted(OPS.items())}


@op("stats", "live health + savings for this store (what `engram stats` prints)")
def _op_stats(root: Path, args: dict) -> object:
    from engram import stats
    return stats.collect(root)


@op("status", "the last maintenance tick's status record")
def _op_status(root: Path, args: dict) -> object:
    path = Path(root) / "daemon_status.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


@op("config-reload", "re-read <store>/config.toml and apply it NOW, without a restart")
def _op_config_reload(root: Path, args: dict) -> object:
    """Apply a config change to the RUNNING daemon."""
    from engram import config as _config
    cfg = _config.load(root)
    return {"applied": {name: getattr(cfg, name) for name, _d, _h in _config.describe()}}


@op("embed", "semantic candidates for a query, from the DAEMON's warm model ")
def _op_embed(root: Path, args: dict) -> object:
    """The whole reason the model lives here: a hook is a fresh process and loading `bge-small` costs 1,555
    ms, which would take the advisor from 0.18 s to ~1.8 s on every shell command.
    """
    from engram import embed
    from engram.store import Store
    query = args.get("query") or ""
    model = _warm_model(root)
    if model is None or not query.strip():
        return {"backend": "lexical", "candidates": []}
    cands = embed.candidates(Store(root), model, query, int(args.get("k", embed.EMBED_TOP_K)))
    return {"backend": "embed", "candidates": [[n, round(s, 4)] for n, s in cands]}


#: Vectors the `similar` op has computed, by text hash — the daemon is long-lived, and a thread sweep asks
#: about the same frames every cycle. Bounded: past this many it is cleared, never grown without end.
_SIMILAR_CACHE: dict[str, list[float]] = {}
SIMILAR_CACHE_MAX = 5000


@op("similar", "meaning scores of given texts against given queries, from the DAEMON's warm model")
def _op_similar(root: Path, args: dict) -> object:
    """`{"queries": [str], "texts": {name: str}}` → `{"backend": "embed"|"lexical", "scores": {name:
    float}}`, each score the HIGHEST cosine similarity of that text to any query. The thread cut's
    meaning half.
    """
    import hashlib

    from engram import links as _links
    queries = [q for q in (args.get("queries") or []) if (q or "").strip()]
    texts = args.get("texts") or {}
    model = _warm_model(root)
    if model is None or not queries or not texts:
        return {"backend": "lexical", "scores": {}}

    def _vec(text: str) -> list[float]:
        key = hashlib.sha256(text[:2000].encode()).hexdigest()
        if key not in _SIMILAR_CACHE:
            if len(_SIMILAR_CACHE) >= SIMILAR_CACHE_MAX:
                _SIMILAR_CACHE.clear()
            v = _links.embed_locked(model, text[:2000])
            v = v[0] if v and isinstance(v[0], list) else v
            norm = sum(x * x for x in v) ** 0.5 or 1.0
            _SIMILAR_CACHE[key] = [float(x) / norm for x in v]
        return _SIMILAR_CACHE[key]

    qv = [_vec(q) for q in queries]
    scores = {name: round(max(sum(a * b for a, b in zip(q, _vec(t or ""))) for q in qv), 4)
              for name, t in texts.items()}
    return {"backend": "embed", "scores": scores}


#: The daemon's ONE model instance. Loaded lazily on first use rather than at startup: a `minimal`
#: profile never touches it, so a default install pays none of the 155 MB ( gates heavy features
#: by CHOICE, not by whether a dependency happens to exist).
_MODEL = None
_MODEL_TRIED = False


def _warm_model(root: Path):
    """The model, or None if this store may not or cannot have one."""
    global _MODEL, _MODEL_TRIED
    if _MODEL_TRIED:
        return _MODEL
    _MODEL_TRIED = True
    try:
        from engram import config, links
        if not config.load(Path(root)).enables("embeddings"):
            _MODEL = None                          # `minimal` profile: no model, no 155 MB
            return None
        _MODEL = links._embed_model()
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("control", "loading the embedding model", exc)
        _MODEL = None
    return _MODEL


@op("advise", "run the advisor from the DAEMON's warm process — item 22's fast path")
def _op_advise(root: Path, args: dict) -> object:
    """The advisor, without paying Python startup and 500 ms of imports per invocation."""
    out: list[str] = []
    from engram import cli as _cli
    # the DAEMON is no session's process, exactly as the advisor server is not: a hook payload's
    # session comes in `args["session"]` (the caller's door answer), and is never opened or resolved here — the
    # door in this process would bind a session to the daemon.
    stdin = bool(args.get("stdin"))
    code = _cli.cmd_advise(root, args.get("terminal"), stdin,
                           args.get("context"), measure=False,
                           checkpoint=args.get("checkpoint"), project=args.get("project"),
                           emit=out.append, payload=args.get("payload"),
                           session_id=str(args.get("session") or "") if stdin else None)
    return {"exit": code, "stdout": "\n".join(out)}


@op("advisor-down", "a hook could not reach the advisor process — heal it or declare FATAL")
def _op_advisor_down(root: Path, args: dict) -> object:
    """across the process boundary."""
    from engram import advisor_server as _adv
    from engram import logs as _logs

    reason = str(args.get("reason", ""))[:200]
    try:
        pid = _adv.spawn(root)
        if pid is None:
            # ⚖️ INFO, not ERROR. The advisor answered our health probe, so this is a hook that timed
            # out against a BUSY advisor — real, worth seeing, and not an outage. At ERROR it also
            # inflated `doctor`'s `swallowed-errors` corpus fault with a non-failure.
            _logs.get("daemon").info(
                "a hook could not reach the advisor (%s) — it was already answering when checked, "
                "so nothing was restarted", reason)
            return {"healed": "already-answering", "reason": reason}
        _logs.get("daemon").error("advisor unreachable (%s) — restarted it as pid %s", reason, pid)
        return {"healed": "restarted", "pid": pid, "reason": reason}
    except Exception as exc:                       # noqa: BLE001
        # ⛔ FATAL is SAID, never inferred from silence. A daemon that cannot restart the advisor is
        # an outage the operator has to know about, and `journalctl` is where they look.
        _logs.get("daemon").critical("FATAL: cannot restart the advisor: %s: %s",
                                     type(exc).__name__, exc)
        return {"fatal": f"{type(exc).__name__}: {exc}", "reason": reason}

@op("shutdown", "finish the current wait and exit cleanly — an update asks this before it installs")
def _op_shutdown(root: Path, args: dict) -> object:
    return {"scheduled": "shutdown"}


@op("tick", "run a full maintenance sweep now (~90s on a 1k-page store — scheduled, not awaited)")
def _op_tick(root: Path, args: dict) -> object:
    return {"scheduled": "tick"}


@op("reindex", "rebuild the index now (scheduled, not awaited)")
@op("sync-now", "push this store to its configured transport NOW")
def _op_sync_now(root: Path, args: dict) -> object:
    """The IMMEDIATE path. The poll gets a change onto the wire within `sync_poll_interval`; this gets it
    there now — for a laptop about to close, or a session handing off to another machine.
    """
    from engram.sync import auto
    state = auto.State()
    r = auto.sync_if_changed(root, state)
    if r is None:
        return {"synced": False, "reason": "sync is disabled, unconfigured, or nothing changed"}
    return {"synced": not r.get("error"), "pushed": r.get("pushed", 0), "error": r.get("error")}


@op("sync-status", "is this store actually synced?")
def _op_sync_status(root: Path, args: dict) -> object:
    """The daemon's own view. It is the process that would be doing the syncing, so asking it removes the
    liveness question entirely — if this op answers, the daemon is running.
    """
    from engram.sync import auto
    return auto.status(root, daemon_running=True)


def _op_reindex(root: Path, args: dict) -> object:
    return {"scheduled": "reindex"}


def handle(root: Path, request: dict) -> dict:
    """Dispatch one request. Never raises — a bad op or a broken handler must not kill the daemon."""
    name = request.get("op", "")
    if name not in OPS:
        return {"ok": False, "error": f"unknown op {name!r}", "ops": sorted(OPS)}
    try:
        return {"ok": True, "op": name, "result": OPS[name][0](root, request.get("args") or {})}
    except Exception as exc:                       # a handler bug is reported, never fatal
        from engram import logs as _logs
        _logs.swallowed("control", "handle", exc, advisory=True)
        return {"ok": False, "op": name, "error": repr(exc)}


# ── the client half ──────────────────────────────────────────────────────────────────────────────
def call(root: Path, op_name: str, args: dict | None = None,
         timeout: float = CLIENT_TIMEOUT_S) -> dict | None:
    """Ask the daemon to run `op_name`. Returns its reply, or **None if the daemon is unreachable**."""
    path = socket_path(root)
    if not path.exists():
        return None
    try:
        with localsock.connect(path, timeout) as s:          # a Unix socket, or the Windows channel
            s.sendall((json.dumps({"op": op_name, "args": args or {}}) + "\n").encode())
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
        return json.loads(buf.decode() or "{}")
    except (OSError, ValueError):
        return None                                # unreachable, wedged, or talking nonsense


# ── the server half ──────────────────────────────────────────────────────────────────────────────
def listen(root: Path) -> "localsock.Listener | None":
    """Bind the control socket, owner-only. Returns None if it cannot be bound."""
    if unavailable_reason(root):
        return None
    path = socket_path(root)
    try:
        from engram.paths import private_home
        private_home()                             # ensures ~/.engram exists AND is 0700
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)                   # mkdir(exist_ok) never re-permissions what it finds
        if path.exists():
            path.unlink()
        # a Unix socket chmod'ed 0600 where the OS has them; on Windows the authenticated, encrypted
        # loopback channel, its endpoint written owner-only at the same path. The store is already 0700, so the mode
        # is defence in depth — the stance `paths.open_private_write` takes.
        s = localsock.listen(path, 8)
        # Record WHICH store this socket serves, so a later sweep can identify it instead of
        # inferring from whether anyone answers — see `sidecar_path` for why that inference is unsafe.
        from engram.paths import open_private_write
        with open_private_write(sidecar_path(root)) as f:
            f.write(str(Path(root).resolve()) + "\n")
        return s
    except OSError:
        return None


def serve_forever(server: "localsock.Listener", root: Path, schedule) -> None:
    """Answer control requests continuously, on a THREAD, for as long as the daemon lives."""
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            return                                 # socket closed — the daemon is shutting down
        with conn:
            try:
                conn.settimeout(CLIENT_TIMEOUT_S)
                buf = b""
                while not buf.endswith(b"\n") and len(buf) < 1 << 20:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                request = json.loads(buf.decode() or "{}")
                name = request.get("op")
                if name in SLOW_OPS:
                    schedule(name)                 # the main loop owns the expensive sweep
                    reply = {"ok": True, "op": name, "result": {"scheduled": name}}
                else:
                    reply = handle(root, request)
                    if name in WAKE_OPS:      # answered here, but the cadence loop must notice too
                        schedule(name)
                conn.sendall((json.dumps(reply) + "\n").encode())
            except (OSError, ValueError):
                continue                           # a bad client may not end the server
