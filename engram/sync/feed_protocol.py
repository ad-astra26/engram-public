"""The notice-feed WIRE CONTRACT — the few things both sides must agree on."""
from __future__ import annotations

from hashlib import sha256

#: the feed route, on the ACCOUNT service. Never on the blind object server.
NOTICE_PATH = "/account/notices"

#: how far a feed signature's timestamp may sit from the
#: server's clock. **FIXED BY CONTRACT: widening it widens the replay window**, which is the one thing
#: the timestamp exists to bound.
FEED_SIGNATURE_SKEW_SECONDS = 300


#: the device-grant routes. Both sides import these, so a rename on the server
#: breaks the build rather than a customer's signup ('s root).
DEVICE_CODE_PATH = "/device/code"
DEVICE_TOKEN_PATH = "/device/token"

_GRANT_DOMAIN = b"engram-device-grant\x1e"


def grant_challenge(subject: str, ts: int) -> bytes:
    """The 32 bytes a device signs to open or poll a device grant."""
    return sha256(_GRANT_DOMAIN + f"{subject}:{int(ts)}".encode("utf-8")).digest()


def feed_challenge(account_id: str, ts: int) -> bytes:
    """The 32 bytes a device signs to read its notice feed."""
    return sha256(f"{account_id}:{int(ts)}".encode("utf-8")).digest()


def device_fingerprint(ed25519_public: bytes, x25519_public: bytes) -> str:
    """The human-comparable fingerprint of a device."""
    from hashlib import sha256 as _sha256

    digest = _sha256(b"engram-device-fpr\x1e" + x25519_public
                     + b"\x1e" + ed25519_public).hexdigest()
    return "-".join(digest[i:i + 4] for i in range(0, 16, 4))
