"""`HttpTransport` — the same 3-method contract, over a socket instead of a directory."""
from __future__ import annotations

import urllib.error
import urllib.request

#: How long any single object operation may take. A sync that hangs forever inside the daemon's wait
#: loop leaves the process looking alive while the work is dead, so every call is
#: bounded and a failure is returned rather than waited on.
TIMEOUT_SECONDS = 30.0


class WriteRefused(OSError):
    """The server REFUSED this write and said why."""

    def __init__(self, status: int, reason: str):
        self.status, self.reason = status, reason
        super().__init__(reason or f"the object server refused this write: HTTP {status}")


def _token_from_secrets() -> str | None:
    """The sync token, from machine-scope secrets — `[sync] token` in `~/.engram/secrets.toml`."""
    try:
        from engram.config import machine_secret
        return machine_secret("sync", "token", "auth_token")
    except Exception:      # silent-ok: no secrets file is a normal state, not a failure
        return None


class HttpTransport:
    """Objects over HTTP. `base` is the configured endpoint, e.g. `https://sync.example/o/`."""

    def __init__(self, base: str, token: str | None = None):
        self.base = base if base.endswith("/") else base + "/"
        self._token = token if token is not None else _token_from_secrets()

    def _url(self, oid: str) -> str:
        return self.base + oid

    def _request(self, oid_or_base: str, *, data=None, method="GET"):
        """Every request in one place, so the credential cannot be attached to only some of them."""
        req = urllib.request.Request(oid_or_base, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/octet-stream")
        if self._token:
            req.add_header("Authorization", f"Bearer {self._token}")
        return req

    def put(self, oid: str, blob: bytes) -> None:
        """Write one object, and KEEP the server's reason when it says no."""
        req = self._request(self._url(oid), data=blob, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as r:
                if r.status not in (200, 201, 204):
                    raise WriteRefused(r.status, "")
        except urllib.error.HTTPError as exc:
            # ⚠️ `.read()` is guarded: an error response with an unreadable body must still surface
            # its status, never vanish into a second exception raised while reporting the first.
            try:
                reason = exc.read().decode("utf-8", "replace").strip()
            except Exception:   # noqa: BLE001  # silent-ok: the status is raised on the next line; the unread text is only its detail
                reason = ""
            raise WriteRefused(exc.code, reason) from exc

    def get(self, oid: str) -> bytes | None:
        req = self._request(self._url(oid))
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None                    # absent is a normal answer, never an error
            raise

    def ids(self) -> list[str]:
        """Enumerate. 🔑 A network failure must NOT read as an empty store."""
        req = self._request(self.base)
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as r:
            body = r.read().decode("utf-8", "replace")
        return [ln.strip() for ln in body.splitlines() if ln.strip()]

    def __repr__(self) -> str:                 # appears in `sync-status`, so keep it honest
        return f"HttpTransport({self.base})"
