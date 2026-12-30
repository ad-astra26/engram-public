"""`openssl enc -aes-256-cbc -pbkdf2 -salt -pass file:<key>`, byte for byte, in Python."""
from __future__ import annotations

import os

SALT_HEADER = b"Salted__"
ITERATIONS = 10_000          # openssl `enc -pbkdf2` default
_BLOCK = 16


def _crypto():
    try:
        from cryptography.hazmat.primitives import hashes, padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except ImportError as exc:   # pragma: no cover — every installer installs it
        raise RuntimeError("encrypted backups need the `cryptography` package: re-run the installer "
                           "(it installs engram with the `secrets` extra)") from exc
    return hashes, padding, Cipher, algorithms, modes, PBKDF2HMAC


def _key_iv(key_bytes: bytes, salt: bytes) -> tuple[bytes, bytes]:
    hashes, _p, _c, _a, _m, PBKDF2HMAC = _crypto()
    password = key_bytes.splitlines()[0] if key_bytes else b""
    d = PBKDF2HMAC(algorithm=hashes.SHA256(), length=48, salt=salt, iterations=ITERATIONS).derive(password)
    return d[:32], d[32:]


class Encryptor:
    """A write-only stream: plaintext in, openssl-format ciphertext out to `sink(bytes)`. `close()`
    finishes it.
    """

    def __init__(self, key_bytes: bytes, sink):
        _h, padding, Cipher, algorithms, modes, _k = _crypto()
        salt = os.urandom(8)
        k, iv = _key_iv(key_bytes, salt)
        self._enc = Cipher(algorithms.AES(k), modes.CBC(iv)).encryptor()
        self._pad = padding.PKCS7(128).padder()
        self._sink = sink
        self._closed = False
        sink(SALT_HEADER + salt)

    def write(self, data: bytes) -> int:
        out = self._enc.update(self._pad.update(bytes(data)))
        if out:
            self._sink(out)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._sink(self._enc.update(self._pad.finalize()) + self._enc.finalize())


class DecryptReader:
    """A read-only stream over openssl-format ciphertext held in memory: `read(n)` returns plaintext. A
    wrong key or a damaged stream USUALLY raises `ValueError` (bad padding) — but this format has no
    authentication, and ~1 in 256 times the random last block passes the padding check and garbage is
    returned. A backup is never trusted to this: `vault` checks its MAC over the ciphertext
    (Encrypt-then-MAC) before a byte reaches this reader.
    """

    _STEP = 1 << 20

    def __init__(self, key_bytes: bytes, ciphertext: bytes):
        _h, padding, Cipher, algorithms, modes, _k = _crypto()
        if len(ciphertext) < 16 or not ciphertext.startswith(SALT_HEADER):
            raise ValueError("not an openssl salted ciphertext")
        k, iv = _key_iv(key_bytes, ciphertext[8:16])
        self._dec = Cipher(algorithms.AES(k), modes.CBC(iv)).decryptor()
        self._unpad = padding.PKCS7(128).unpadder()
        self._ct, self._pos, self._buf, self._done = ciphertext, 16, b"", False

    def _fill(self, want: int) -> None:
        while len(self._buf) < want and not self._done:
            chunk = self._ct[self._pos:self._pos + self._STEP]
            self._pos += len(chunk)
            if chunk:
                self._buf += self._unpad.update(self._dec.update(chunk))
            else:
                self._buf += self._unpad.update(self._dec.finalize()) + self._unpad.finalize()
                self._done = True

    def read(self, n: int = -1) -> bytes:
        self._fill(float("inf") if n is None or n < 0 else n)
        if n is None or n < 0:
            out, self._buf = self._buf, b""
        else:
            out, self._buf = self._buf[:n], self._buf[n:]
        return out
