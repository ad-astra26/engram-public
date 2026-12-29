"""a `secret`'s value is encrypted AT THE WRITE POINT, so plaintext never reaches disk."""
from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from engram import paths

#: The marker that makes an encrypted value self-describing on disk. A future reader (or a future
#: session with no context) must be able to tell ciphertext from a value that merely looks odd —
#: otherwise "is this encrypted?" is answered by guessing.
PREFIX = "enc:v1:"

#: Where the key lives. Deliberately NOT in the store: the store is synced, backed up and (one day)
#: shared, and a key travelling with its ciphertext is not a key. `~/.engram` is already the private
#: home for exactly this class of material.
KEY_NAME = "secret.key"


class SecretUnavailable(RuntimeError):
    """Encryption could not happen, so the write did not happen. Never degrade to plaintext."""


def key_path() -> Path:
    return paths.private_home_path() / KEY_NAME


def _load_or_create_key() -> bytes:
    """The key, created `0600` BY THE SYSCALL THAT CREATES IT."""
    path = key_path()
    if path.exists():
        return path.read_bytes().strip()

    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    home = paths.private_home()                      # creates 0700 if absent
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, key + b"\n")
    finally:
        os.close(fd)
    del home
    return key


def _fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:                       # the `secrets` extra; the installers include it
        raise SecretUnavailable(
            "storing a secret needs the `cryptography` package — add it with "
            "`engram extras add secrets`; refusing to write plaintext"
        ) from exc
    try:
        return Fernet(_load_or_create_key())
    except SecretUnavailable:
        raise
    except (OSError, ValueError) as exc:
        raise SecretUnavailable(f"the secret key at {key_path()} is unusable: {exc}") from exc


def seal(value: str) -> str:
    """`value` → `enc:v1:<token>`. Idempotent: an already-sealed value is returned unchanged, so a re-save
    or a migration cannot double-encrypt and strand the credential.
    """
    if is_sealed(value):
        return value
    if not str(value).strip():
        raise SecretUnavailable("refusing to seal an empty secret — there is nothing to protect")
    token = _fernet().encrypt(str(value).encode("utf-8"))
    return PREFIX + token.decode("ascii")


def is_sealed(value: str) -> bool:
    return str(value or "").startswith(PREFIX)


def unseal(value: str) -> str:
    """`enc:v1:<token>` → the plaintext. Raises rather than returning the ciphertext on failure: a caller
    that printed `enc:v1:…` as if it were the password would look like it worked.
    """
    if not is_sealed(value):
        raise SecretUnavailable("this value is not sealed — refusing to present it as decrypted")
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretUnavailable(
            "the secret cannot be decrypted with this key — the key was rotated or the page was "
            "copied from another machine") from exc


def held(root: Path) -> int:
    """How many `secret` pages the store holds: the pages whose value only this machine's key opens."""
    from engram.store import Store

    return sum(1 for page in Store(root).pages() if (page.kind or "") == "secret")


def reveal(root: Path, handle: str) -> str:
    """The plaintext of the `secret` page whose `id` is `handle`. The ONLY read path."""
    from engram.store import Store

    for page in Store(root).pages():
        if (page.kind or "") != "secret":
            continue
        body = page.raw or ""
        if not re.search(rf"(?m)^\s*(?:\*\*Id:\*\*\s*)?{re.escape(handle)}\s*$", body) \
                and f"id: {handle}" not in body and handle not in (page.summary or ""):
            continue
        match = re.search(rf"{re.escape(PREFIX)}[A-Za-z0-9_\-=]+", body)
        if not match:
            raise SecretUnavailable(
                f"the page for {handle!r} carries no sealed value — it predates sealed secrets and its "
                f"credential is still in plaintext; re-save it to seal it")
        return unseal(match.group(0))
    raise KeyError(f"no secret page with id {handle!r}")
