"""The local channel between engram's processes keeps what a Unix socket's file permission kept."""
from __future__ import annotations

import socket
import threading

import pytest

pytest.importorskip("cryptography", reason="the `secrets` extra is not installed")

from engram import localsock  # noqa: E402

SECRET = b"my prompt mentions the payroll export"


@pytest.fixture(autouse=True)
def _tcp(monkeypatch):
    monkeypatch.setenv("ENGRAM_LOCALSOCK", "tcp")


def _serve_once(listener, seen: list):
    """Accept one authenticated peer, read one line, echo it back upper-cased."""
    def run():
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        with conn:
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
            seen.append(buf)
            conn.sendall(buf.upper())
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def test_an_engram_client_and_server_talk(tmp_path):
    ep = tmp_path / "control.sock"
    lst = localsock.listen(ep, 4)
    seen: list = []
    t = _serve_once(lst, seen)
    with localsock.connect(ep, 5) as c:
        c.sendall(SECRET + b"\n")
        got = b""
        while not got.endswith(b"\n"):
            got += c.recv(65536)
    t.join(5)
    lst.close()
    assert seen == [SECRET + b"\n"] and got == SECRET.upper() + b"\n"


def test_two_listeners_never_share_a_port(tmp_path):
    a, b = localsock.listen(tmp_path / "a.sock", 1), localsock.listen(tmp_path / "b.sock", 1)
    pa = int((tmp_path / "a.sock").read_text().split()[0])
    pb = int((tmp_path / "b.sock").read_text().split()[0])
    a.close(), b.close()
    assert pa != pb and pa > 0 and pb > 0


def test_a_client_without_the_token_is_never_served(tmp_path):
    ep = tmp_path / "control.sock"
    lst = localsock.listen(ep, 4)
    seen: list = []
    t = _serve_once(lst, seen)
    port = int(ep.read_text().split()[0])
    forged = tmp_path / "forged.sock"
    forged.write_text(f"{port} {'00' * 32}\n")
    with pytest.raises(OSError):
        with localsock.connect(forged, 3) as c:
            c.sendall(b"run an op for me\n")
            c.recv(10)
    lst.close()
    t.join(5)
    assert seen == [], f"a client that does not hold the token was served: {seen}"


def test_an_impostor_on_the_port_is_sent_nothing(tmp_path):
    """The daemon died, another program took its port: the client stops at the handshake, token and payload
    unsent.
    """
    imp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    imp.bind(("127.0.0.1", 0))
    imp.listen(1)
    port = imp.getsockname()[1]
    token = bytes(range(32))
    ep = tmp_path / "control.sock"
    ep.write_text(f"{port} {token.hex()}\n")
    received = bytearray()

    def impostor():
        conn, _ = imp.accept()
        conn.settimeout(3)
        try:
            received.extend(conn.recv(4096))
            conn.sendall(b"\0" * 64)                   # a reply that cannot carry the server proof
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                received.extend(chunk)
        except OSError:
            pass
        conn.close()
    t = threading.Thread(target=impostor, daemon=True)
    t.start()
    with pytest.raises(OSError):
        with localsock.connect(ep, 3) as c:
            c.sendall(SECRET + b"\n")
    t.join(5)
    imp.close()
    assert token not in received and token.hex().encode() not in received, "the client gave the impostor its token"
    assert SECRET not in received, "the client sent its payload to a server that never proved itself"


def test_what_crosses_the_wire_is_ciphertext(tmp_path):
    """A relay between client and server — what a capture driver would see — never sees the payload."""
    ep = tmp_path / "control.sock"
    lst = localsock.listen(ep, 4)
    real_port, token = ep.read_text().split()
    relay = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    relay.bind(("127.0.0.1", 0))
    relay.listen(1)
    wire = bytearray()

    def pipe(src, dst):
        try:
            while (chunk := src.recv(65536)):
                wire.extend(chunk)
                dst.sendall(chunk)
        except OSError:
            pass

    def run_relay():
        c, _ = relay.accept()
        s = socket.create_connection(("127.0.0.1", int(real_port)))
        threading.Thread(target=pipe, args=(c, s), daemon=True).start()
        pipe(s, c)
    threading.Thread(target=run_relay, daemon=True).start()
    seen: list = []
    t = _serve_once(lst, seen)
    via = tmp_path / "via.sock"
    via.write_text(f"{relay.getsockname()[1]} {token}\n")
    with localsock.connect(via, 5) as c:
        c.sendall(SECRET + b"\n")
        got = b""
        while not got.endswith(b"\n"):
            got += c.recv(65536)
    t.join(5)
    lst.close(), relay.close()
    assert got == SECRET.upper() + b"\n", "the relayed conversation did not complete — the proof below would be vacuous"
    assert SECRET not in wire and SECRET.upper() not in wire, "the payload crossed the wire in the clear"
    assert bytes.fromhex(token) not in wire, "the token crossed the wire"
