"""The CLIENT's view of the account service — the half found missing."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

#: Seconds. A signup is a human waiting at a terminal — long enough for a slow processor round-trip,
#: short enough that a black-holed origin does not hang the command forever.
TIMEOUT_SECONDS = 30.0

#: The routes this client calls. `tests/test_signup_command.py::test_every_path_this_client_calls_
#: IS_A_REAL_ROUTE` asserts each one against `web/app.py`'s route table, so renaming a route on the
#: server breaks the build rather than breaking a customer's signup.
SIGNUP_START = "/signup/start"
SIGNUP_COMPLETE = "/signup/complete"


class AccountServiceError(RuntimeError):
    """The service refused, or could not be reached. Carries the status when there was one."""

    def __init__(self, message: str, *, status: int = 0, detail: str = ""):
        super().__init__(message)
        self.status, self.detail = status, detail


def _origin(origin: str) -> str:
    origin = (origin or "").strip().rstrip("/")
    if not origin:
        # 🚨 The same refusal `notice_feed.fetch` makes. A client that invents a hostname is a client
        # that talks to somebody else's server — and at signup it would send an account id there.
        raise AccountServiceError(
            "no account service is configured — set `account_service_origin`, or pass "
            "--account-service. Guessing one would post your account id to a stranger.")
    return origin


def post(origin: str, path: str, payload: dict) -> dict:
    """POST JSON, return the decoded answer. Raises `AccountServiceError` on anything else."""
    url = _origin(origin) + path
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = {}
        raise AccountServiceError(
            doc.get("error") or f"the account service answered HTTP {exc.code}",
            status=exc.code, detail=str(doc.get("detail") or "")) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise AccountServiceError(f"cannot reach the account service at {url}: {exc}") from exc
    except ValueError as exc:
        raise AccountServiceError(f"the account service sent a malformed answer: {exc}") from exc


def _signed(subject: str, ed25519_public: bytes) -> dict:
    """The signature fields every grant call carries."""
    import time

    from engram.sync import challenge, feed_protocol
    ts = int(time.time())
    sig = challenge.sign_challenge(feed_protocol.grant_challenge(subject, ts))
    return {"ed25519_public": ed25519_public.hex(), "ts": ts, "signature": sig.hex()}


def request_login_link(origin: str, *, account_id: str, ed25519_public: bytes) -> dict:
    """`POST /auth/link` — ask for a one-time dashboard URL."""
    return post(origin, "/auth/link", {"account_id": account_id,
                                       **_signed(account_id, ed25519_public)})


def open_grant(origin: str, *, account_id: str, ed25519_public: bytes, x25519_public: bytes,
               purpose: str = "signup") -> dict:
    """Open an RFC 8628 device grant. Returns the answer verbatim."""
    from engram.sync import feed_protocol
    return post(origin, feed_protocol.DEVICE_CODE_PATH, {
        "account_id": account_id, "x25519_public": x25519_public.hex(),
        "purpose": purpose, **_signed(account_id, ed25519_public)})


def await_grant(origin: str, *, device_code: str, interval: float, expires_in: float,
                on_wait=None, sleep=None, now=None) -> dict:
    """Poll until the human finishes in the browser (RFC 8628)."""
    import time as _time

    from engram.sync import keyring
    sleep = sleep or _time.sleep
    clock = now or _time.time
    deadline = clock() + expires_in
    ed_pub, _sec = keyring.device_signing_keys()
    told_waiting = False

    while clock() < deadline:
        answer = post(origin, "/device/token",
                      {"device_code": device_code, **_signed(device_code, ed_pub)})
        err = str(answer.get("error") or "")
        if not err:
            return answer
        if err == "slow_down":
            interval *= 2
            if on_wait:
                on_wait(f"the service asked us to slow down — checking every {interval:.0f}s now")
        elif err == "authorization_pending":
            if on_wait and not told_waiting:
                on_wait("waiting for you to finish in the browser…")
                told_waiting = True
        elif err == "access_denied":
            raise AccountServiceError(
                "that request was declined in the browser. Nothing was created.")
        else:
            raise AccountServiceError(
                f"the sign-in code is no longer valid ({err}). Run `engram signup` again for a "
                f"new one — your recovery phrase and account id do not change.")
        sleep(interval)

    raise AccountServiceError(
        "that sign-in code expired before the browser finished. Run `engram signup` again — it "
        "resumes where you left off, and your recovery phrase does not change.")
