"""Where sealed objects go — and the seam that keeps the server REPLACEABLE."""
from __future__ import annotations

from engram.paths import atomic_write_stream  # the one writer

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class Transport(Protocol):
    """The WHOLE contract a server must satisfy — three methods over opaque `(id, blob)` pairs."""

    def put(self, oid: str, blob: bytes) -> None: ...
    def get(self, oid: str) -> bytes | None: ...
    def ids(self) -> list[str]: ...


#: scheme -> factory taking the raw config string. A registry rather than an `if/elif` chain because
#: 's point is that a transport can be ADDED WITHOUT EDITING THIS FILE — that is the difference
#: between "the later OSS server is a packaging job" and "the later OSS server is a fork".
_SCHEMES: dict[str, object] = {}


def register(scheme: str, factory) -> None:
    """Teach the resolver a scheme. Third-party servers register their own; we ship the ones below."""
    _SCHEMES[scheme] = factory


#: Hosts for which plaintext `http://` is acceptable — the loopback family, where there is no wire to
#: eavesdrop on. Everything else must be TLS.
_LOOPBACK = ("localhost", "127.0.0.1", "[::1]", "::1")


def _http(spec: str):
    """Imported lazily so the network client is not loaded by a store that never syncs over one."""
    from urllib.parse import urlparse

    from engram.sync.http_transport import HttpTransport

    if spec.startswith("http://"):
        host = (urlparse(spec).hostname or "").lower()
        if host not in _LOOPBACK:
            raise ValueError(
                f"refusing a plaintext http:// endpoint for {host!r} — the sync token would cross "
                f"the wire in the clear on every request. Use https://, or terminate TLS at a proxy "
                f"and point this at loopback.")
    return HttpTransport(spec)


# Shipped schemes. `http`/`https` point at our own object server (`server/app.py`) — but nothing in
# the client privileges it: it is selected by the same `sync_transport` string as any other, which is
# the whole content of 's "a server that is not ours".
register("http", _http)
register("https", _http)


def from_uri(spec: str):
    """Turn a `sync_transport` CONFIG STRING into a transport. The ONE place that mapping happens."""
    if "://" not in spec:
        return FilesystemTransport(Path(spec).expanduser())
    scheme, _, rest = spec.partition("://")
    if scheme == "file":
        return FilesystemTransport(Path(rest).expanduser())
    factory = _SCHEMES.get(scheme)
    if factory is None:
        known = ", ".join(sorted(["file", *_SCHEMES])) or "file"
        raise ValueError(
            f"unknown sync transport scheme {scheme!r} in {spec!r} — known: {known}. "
            f"Refusing rather than treating it as a local directory: that would report a "
            f"successful push into a folder named {scheme!r} that no other device will ever read.")
    tp = factory(spec)
    if not isinstance(tp, Transport):
        missing = [m for m in ("put", "get", "ids") if not callable(getattr(tp, m, None))]
        raise TypeError(
            f"the transport registered for {scheme!r} does not satisfy the protocol — "
            f"missing: {', '.join(missing) or 'unknown'}. The contract is put/get/ids over opaque "
            f"(id, blob) pairs; see engram.sync.transport.Transport.")
    return tp


class FilesystemTransport:
    """A directory of opaque objects. The reference transport, and a real one for a synced folder."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, oid: str) -> Path:
        return self.root / oid[:2] / oid

    def put(self, oid: str, blob: bytes) -> None:
        """Write one object ATOMICALLY — temp file then `rename`."""
        p = self._path(oid)
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_stream(p, (blob,))              # the one writer

    def get(self, oid: str) -> bytes | None:
        p = self._path(oid)
        return p.read_bytes() if p.exists() else None

    def ids(self) -> list[str]:
        """Every object id present, sorted. The only enumeration a client gets."""
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.rglob("*")
                      if p.is_file() and not p.name.startswith("."))

    def __repr__(self) -> str:                      # appears in `sync-status`, so keep it honest
        return f"FilesystemTransport({self.root})"
