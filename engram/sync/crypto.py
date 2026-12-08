"""The seal — what leaves this machine, and what may never."""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path

from engram.paths import private_home, private_home_path

KEY_BYTES = 32
_NONCE_BYTES = 24          # XChaCha20-Poly1305: 192 bits, so random nonces are safe
_ID_BYTES = 16             # 128-bit object ids


class CryptoUnavailable(RuntimeError):
    """The `sync` extra is not installed. Deliberately fatal — never a silent no-op."""


def _sodium():
    """The libsodium bindings, or a refusal that says exactly what to do."""
    try:
        import nacl.bindings as b
    except ImportError as exc:
        raise CryptoUnavailable(
            "engram sync needs libsodium bindings, which are not installed.\n"
            "    Install the extra:  pip install 'engram-ai-memory[sync]'   (or: pip install pynacl)\n"
            "    Sync is REFUSED rather than run unencrypted — that is not a fallback we offer."
        ) from exc
    return b


def subkey(root: bytes, purpose: bytes) -> bytes:
    """A purpose-separated key. One key per job, so a weakness in one cannot reach another."""
    return hashlib.blake2b(b"", key=root, person=purpose.ljust(16, b"\0")[:16],
                           digest_size=KEY_BYTES).digest()


# ── names ────────────────────────────────────────────────────────────────────────────────────────

def object_id(root: bytes, path: str) -> str:
    """A store-relative path as an opaque, keyed id."""
    mac = hmac.new(subkey(root, b"engram-name"), path.encode("utf-8"), hashlib.sha256).digest()
    return mac[:_ID_BYTES].hex()


# ── the seal ─────────────────────────────────────────────────────────────────────────────────────

# ── sealing under an EPOCH, so a rotation never orphans history ──────────────────────────

_MAGIC = b"EG1"
_EPOCH_BYTES = 4


def epoch_of(blob: bytes) -> int:
    """Which epoch key opens this object. Raises on anything not in the versioned format."""
    if not blob.startswith(_MAGIC):
        raise ValueError("not an epoch-sealed object (pre-keyring format — re-push the store)")
    return int.from_bytes(blob[len(_MAGIC):len(_MAGIC) + _EPOCH_BYTES], "big")


def seal_for(tp, plaintext: bytes, vault: str | None = None) -> bytes:
    """Seal under the vault's CURRENT epoch, taken from the keyring on `tp`."""
    from engram.sync import keyring
    ring = keyring.load(tp, vault or keyring.DEFAULT_VAULT)
    return _seal_epoch(ring.epochs[ring.current], ring.current, plaintext)


def open_for(tp, blob: bytes, vault: str | None = None) -> bytes:
    """Open under whichever epoch the object names — which is why history survives a rotation."""
    from engram.sync import keyring
    ring = keyring.load(tp, vault or keyring.DEFAULT_VAULT)
    ep = epoch_of(blob)
    key = ring.epochs.get(ep)
    if key is None:
        raise keyring.KeyringError(
            f"this device has no key for epoch {ep}. Either it was enrolled before that epoch was "
            f"minted, or it has been REVOKED — both are refusals, never a silent empty read.")
    return _unseal_epoch(key, blob)


_LEN_BYTES = 4
_PAD_FLOOR = 512


def _bucket(n: int) -> int:
    size = _PAD_FLOOR
    while size < n:
        size *= 2
    return size


def _seal_epoch(key: bytes, epoch: int, plaintext: bytes) -> bytes:
    b = _sodium()
    body = len(plaintext).to_bytes(_LEN_BYTES, "big") + plaintext
    body = body + b"\0" * (_bucket(len(body)) - len(body))
    nonce = os.urandom(_NONCE_BYTES)
    ct = b.crypto_aead_xchacha20poly1305_ietf_encrypt(body, None, nonce, key)
    return _MAGIC + epoch.to_bytes(_EPOCH_BYTES, "big") + nonce + ct


def _unseal_epoch(key: bytes, blob: bytes) -> bytes:
    b = _sodium()
    body = blob[len(_MAGIC) + _EPOCH_BYTES:]
    if len(body) < _NONCE_BYTES:
        raise ValueError("sealed object is too short to contain a nonce")
    plain = b.crypto_aead_xchacha20poly1305_ietf_decrypt(
        body[_NONCE_BYTES:], None, body[:_NONCE_BYTES], key)
    n = int.from_bytes(plain[:_LEN_BYTES], "big")
    if n > len(plain) - _LEN_BYTES:
        raise ValueError("sealed object declares a length longer than it holds")
    return plain[_LEN_BYTES:_LEN_BYTES + n]
