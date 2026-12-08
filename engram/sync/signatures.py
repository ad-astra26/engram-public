"""Signature VERIFICATION — public keys only, no secret ever."""
from __future__ import annotations


#: The width `engram/sync/challenge.py` mints. Restated here rather than imported, deliberately:
#: importing it would pull the signer back in and undo the entire point of this module.
CHALLENGE_BYTES = 32


def verify_challenge(public_key: bytes, challenge: bytes, signature: bytes) -> bool:
    """Verify a detached Ed25519 signature over a challenge."""
    import nacl.bindings as b

    try:
        return b.crypto_sign_open(bytes(signature) + bytes(challenge), bytes(public_key)) == challenge
    except Exception:      # silent-ok: a verification failure has exactly one answer: no. Logging each one hands an attacker a log-flood
        return False
