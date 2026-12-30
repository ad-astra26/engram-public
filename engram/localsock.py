"""The local channel between engram's own processes — the daemon's control API and the advisor."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
import socket
import struct
import sys
from pathlib import Path

#: The handshake's greeting — a client that does not open with it is not engram, and is dropped.
MAGIC = b"ENGRAM-LOCAL-1\n"
NONCE_BYTES = 32
#: A peer must finish the handshake within this, so a silent connection cannot hold the accept loop.
HANDSHAKE_S = 2.0
#: The largest single frame either side will read — a hostile length prefix cannot make us allocate more.
MAX_FRAME = 16 * 1024 * 1024
CHUNK = 1024 * 1024


def tcp_mode() -> bool:
    """TCP-with-the-handshake on Windows (no AF_UNIX). `ENGRAM_LOCALSOCK=tcp` selects it elsewhere, so the
    Windows channel is exercised by the suite on every OS rather than only on the one CI machine that
    needs it.
    """
    return not hasattr(socket, "AF_UNIX") or os.environ.get("ENGRAM_LOCALSOCK") == "tcp"


def unavailable_reason() -> str | None:
    """Why the TCP channel cannot run here, or None. Its encryption needs the `cryptography` package, which
    every installer installs (the `secrets` extra); without it the channel is refused, never run in the
    clear.
    """
    if not tcp_mode():
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305  # noqa: F401
    except ImportError:
        return ("the local channel on this system needs the `cryptography` package (install engram with the "
                "`secrets` extra: re-run the installer)")
    return None


# ── the endpoint file (TCP mode) ──────────────────────────────────────────────────────────────────────

def _write_endpoint(path: Path, port: int, token: bytes) -> None:
    from engram import paths
    paths.atomic_write(path, f"{port} {token.hex()}\n", private=True)


def _read_endpoint(path: Path) -> tuple[int, bytes]:
    try:
        port, tok = Path(path).read_text(encoding="utf-8").split()
        return int(port), bytes.fromhex(tok)
    except (OSError, ValueError) as exc:
        raise ConnectionRefusedError(f"no readable engram endpoint at {path}: {exc}") from exc


# ── the encrypted connection ──────────────────────────────────────────────────────────────────────────

def _mac(token: bytes, label: bytes, nc: bytes, ns: bytes) -> bytes:
    return hmac.new(token, label + nc + ns, hashlib.sha256).digest()


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return buf
        buf += chunk
    return buf


class SecureConn:
    """A connected TCP socket after the handshake: each `sendall` is one or more authenticated, encrypted
    frames, and `recv` returns plaintext. Tampering, replay or a wrong key fails the frame and closes
    the stream (`ConnectionError`, an `OSError`, which every caller already treats as "unreachable").
    """

    def __init__(self, sock: socket.socket, send_key: bytes, recv_key: bytes):
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        self._sock = sock
        self._tx, self._rx = ChaCha20Poly1305(send_key), ChaCha20Poly1305(recv_key)
        self._tx_n = self._rx_n = 0
        self._buf = b""

    def settimeout(self, t):
        self._sock.settimeout(t)

    def sendall(self, data: bytes) -> None:
        for i in range(0, max(len(data), 1), CHUNK):
            nonce = b"\0\0\0\0" + struct.pack(">Q", self._tx_n)
            self._tx_n += 1
            ct = self._tx.encrypt(nonce, data[i:i + CHUNK], None)
            self._sock.sendall(struct.pack(">I", len(ct)) + ct)

    def recv(self, n: int) -> bytes:
        if not self._buf:
            head = _recv_exact(self._sock, 4)
            if len(head) < 4:
                return b""                                   # the peer closed: end of stream, as a socket says it
            (size,) = struct.unpack(">I", head)
            if size > MAX_FRAME + 16:
                self.close()
                raise ConnectionError(f"engram local channel: a {size}-byte frame is over the {MAX_FRAME} limit")
            ct = _recv_exact(self._sock, size)
            nonce = b"\0\0\0\0" + struct.pack(">Q", self._rx_n)
            self._rx_n += 1
            try:
                self._buf = self._rx.decrypt(nonce, ct, None)
            except Exception as exc:                         # InvalidTag: tampered, replayed or not ours
                self.close()
                raise ConnectionError("engram local channel: a frame failed authentication") from exc
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def close(self) -> None:
        self._sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _client_handshake(sock: socket.socket, token: bytes) -> SecureConn:
    nc = secrets.token_bytes(NONCE_BYTES)
    sock.sendall(MAGIC + nc)
    reply = _recv_exact(sock, NONCE_BYTES + 32)
    if len(reply) != NONCE_BYTES + 32:
        raise ConnectionError("engram local channel: the server did not complete the handshake")
    ns, proof = reply[:NONCE_BYTES], reply[NONCE_BYTES:]
    if not hmac.compare_digest(proof, _mac(token, b"server", nc, ns)):
        raise ConnectionError("engram local channel: the server could not prove it holds this store's token")
    sock.sendall(_mac(token, b"client", nc, ns))
    return SecureConn(sock, _mac(token, b"key-c2s", nc, ns), _mac(token, b"key-s2c", nc, ns))


def _server_handshake(sock: socket.socket, token: bytes) -> SecureConn:
    hello = _recv_exact(sock, len(MAGIC) + NONCE_BYTES)
    if len(hello) != len(MAGIC) + NONCE_BYTES or not hello.startswith(MAGIC):
        raise ConnectionError("not an engram client")
    nc, ns = hello[len(MAGIC):], secrets.token_bytes(NONCE_BYTES)
    sock.sendall(ns + _mac(token, b"server", nc, ns))
    proof = _recv_exact(sock, 32)
    if not hmac.compare_digest(proof, _mac(token, b"client", nc, ns)):
        raise ConnectionError("the client could not prove it holds this store's token")
    return SecureConn(sock, _mac(token, b"key-s2c", nc, ns), _mac(token, b"key-c2s", nc, ns))


# ── the two doors ─────────────────────────────────────────────────────────────────────────────────────

class Listener:
    """What `listen` returns: `accept()` hands back only a peer that completed the handshake (TCP mode); a
    peer that did not is closed and the next one is awaited, so a stranger costs the loop at most
    `HANDSHAKE_S`.
    """

    def __init__(self, sock: socket.socket, token: bytes | None, path: Path):
        self._sock, self._token, self._path = sock, token, Path(path)
        # What makes the file at `path` OURS. A bound Unix socket keeps its inode reserved, so the inode says it; an
        # endpoint file does not — once deleted, a successor's new file can reuse the inode number — so there it is
        # the exact text written, which carries this listener's own port and token.
        self._mine = path.read_text(encoding="utf-8") if token is not None else os.stat(path).st_ino

    def owns(self, path: Path) -> bool:
        """Is the file at `path` still the one this listener created? A replaced one belongs to its successor."""
        try:
            if self._token is not None:
                return Path(path).read_text(encoding="utf-8") == self._mine
            return os.stat(path).st_ino == self._mine
        except OSError:
            return False                                 # silent-ok: gone — nothing of ours to remove

    def accept(self):
        while True:
            conn, addr = self._sock.accept()
            if self._token is None:
                return conn, addr
            try:
                conn.settimeout(HANDSHAKE_S)
                secure = _server_handshake(conn, self._token)
                conn.settimeout(None)
                return secure, addr
            except OSError:
                conn.close()                             # silent-ok: a stranger or a dead client — refused, never served

    def settimeout(self, t) -> None:
        self._sock.settimeout(t)

    def close(self) -> None:
        # A thread blocked in `accept()` is NOT woken by `close()` on Linux: it sleeps on, and `control.serve_forever`'s
        # own exit (*"socket closed — the daemon is shutting down"*) never ran. `shutdown` wakes it.
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:                                  # silent-ok: refused on a listening socket by some OSes — it is closed next either way, as before
            pass
        self._sock.close()


SUN_PATH_MAX = 107 if sys.platform.startswith("linux") else 103


def short_spelling() -> bool:
    """Can a socket whose path does not fit `SUN_PATH_MAX` be named another way on this system? On Linux it
    can: through an open descriptor of its folder, `/proc/self/fd/<n>/<name>`.
    """
    return sys.platform.startswith("linux") and os.path.isdir("/proc/self/fd")


def path_reason(path: Path) -> str | None:
    """Why a socket at `path` cannot be bound or reached on this system, or None. The ONE rule, for every
    socket engram has: each measures ITS OWN path. (The control socket's check used to be the only one,
    and it passed the advisor's name beside it, 8 bytes longer, which then died at `bind` unheard.)
    """
    if tcp_mode():
        return None
    n = len(os.fsencode(str(path)))
    if n <= SUN_PATH_MAX or short_spelling():
        return None
    return (f"the socket path is {n} bytes, over this system's {SUN_PATH_MAX}-byte limit for a Unix socket — "
            f"set ENGRAM_HOME to a shorter folder")


@contextlib.contextmanager
def _address(path: Path):
    """What to hand the system as the address of the socket at `path`. The path itself when it fits. When
    it does not, a SHORT SPELLING OF THE SAME PLACE: its folder is opened and the socket is named
    through that descriptor. The socket never moves: it is created, found, chmod'ed and removed at
    `path` like any other, inside the private home.
    """
    raw = str(path)
    if len(os.fsencode(raw)) <= SUN_PATH_MAX:
        yield raw
        return
    if (why := path_reason(path)):
        raise OSError(why)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        yield f"/proc/self/fd/{fd}/{path.name}"
    finally:
        os.close(fd)


def listen(path: Path, backlog: int) -> Listener:
    """Bind the channel at `path`. Raises `OSError` when it cannot; callers already treat that as "no API"."""
    path = Path(path)
    if not tcp_mode():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with _address(path) as address:
                s.bind(address)
        except OSError:
            s.close()
            raise
        os.chmod(path, 0o600)                            # filesystem permission IS the authentication here
        s.listen(backlog)
        return Listener(s, None, path)
    reason = unavailable_reason()
    if reason:
        raise OSError(reason)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    s.bind(("127.0.0.1", 0))                             # port 0: the OS picks a free one — never a collision
    s.listen(backlog)
    token = secrets.token_bytes(32)
    _write_endpoint(path, s.getsockname()[1], token)
    return Listener(s, token, path)


def connect(path: Path, timeout: float):
    """A connected channel to the listener at `path`, with `timeout` set. Raises `OSError` when nobody
    answers — or, in TCP mode, when whoever answers cannot prove it holds the token (it has then been
    sent nothing).
    """
    path = Path(path)
    if not tcp_mode():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            with _address(path) as address:
                s.connect(address)
        except OSError:
            s.close()
            raise
        return s
    reason = unavailable_reason()
    if reason:
        raise OSError(reason)
    port, token = _read_endpoint(path)
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        secure = _client_handshake(s, token)
    except OSError:
        s.close()
        raise
    secure.settimeout(timeout)
    return secure
