"""login is a challenge signed by the DEVICE key. The phrase signs nothing."""
from __future__ import annotations

import os

#: A server-issued challenge. 32 bytes is the same width as the keys it authenticates against, and
#: enough that a replayed or guessed value is not a threat model.
CHALLENGE_BYTES = 32


def new_challenge() -> bytes:
    """A fresh challenge. **The SERVER mints this** — a client-chosen challenge is not a challenge, it is a
    signature the client could have prepared in advance.
    """
    return os.urandom(CHALLENGE_BYTES)


def sign_challenge(challenge: bytes) -> bytes:
    """Sign a login challenge with THIS DEVICE's Ed25519 key."""
    if len(challenge) != CHALLENGE_BYTES:
        raise ValueError(f"a challenge is {CHALLENGE_BYTES} bytes, not {len(challenge)}")

    import nacl.bindings as b

    from engram.sync.keyring import device_signing_keys

    _pub, secret = device_signing_keys()
    return b.crypto_sign(challenge, secret)[:64]


def verify_challenge(public_key: bytes, challenge: bytes, signature: bytes) -> bool:
    """Delegates to `engram/sync/signatures.py` — ONE verifier, not two."""
    from engram.sync.signatures import verify_challenge as _verify

    return _verify(public_key, challenge, signature)
