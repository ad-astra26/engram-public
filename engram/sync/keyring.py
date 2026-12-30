"""The epoch keyring — who may read, and from when."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from engram.paths import partial_path, private_home, private_home_path

#: The keyring's reserved object "path" — sealed and named like any other object (see `engine`).
KEYRING = "\x00keyring"

_KEY_BYTES = 32

DEFAULT_VAULT = "default"

PASSWORD_KDF_OPSLIMIT = 4
PASSWORD_KDF_MEMLIMIT = 1073741824                  # 1 GiB
#: Bytes of salt stored beside the ring. Public by design: a salt defeats precomputation, it is not
#: a secret, and putting it in the ring is what lets any device re-derive the same member.
PASSWORD_SALT_BYTES = 16

MIN_PASSWORD_LENGTH = 12

KDF_PROFILES = {
    "high":     {"name": "high",     "opslimit": 4, "memlimit": 1073741824,
                 "why": "strongest — Argon2id SENSITIVE. Needs ~1 GiB free while you log in."},
    "moderate": {"name": "moderate", "opslimit": 3, "memlimit": 268435456,
                 "why": "strong — Argon2id MODERATE. Needs ~256 MiB."},
    "low":      {"name": "low",      "opslimit": 4, "memlimit": 67108864,
                 "why": "weaker, and honest about it — ~64 MiB. Extra rounds recover a little of "
                        "what the smaller memory gives up, but a stolen vault is cheaper to attack."},
}


def available_memory_bytes() -> int:
    """What this machine can actually spare, or 0 when it cannot be read."""
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except Exception:                  # silent-ok: an unreadable /proc is answered by the caller's
        # own fallback (it recommends the middle profile), and there is no failure to report — this
        # machine simply did not say, which is a normal answer on a non-Linux host.
        pass
    return 0


def recommend_kdf(available_bytes: int | None = None) -> dict:
    """The profile THIS machine can afford, with the reason — never a hardcoded default."""
    avail = available_memory_bytes() if available_bytes is None else available_bytes
    if not avail:
        return KDF_PROFILES["moderate"]        # the machine did not say; do not guess upward
    for name in ("high", "moderate", "low"):
        if KDF_PROFILES[name]["memlimit"] * 2 <= avail:
            return KDF_PROFILES[name]
    return KDF_PROFILES["low"]


class KeyringError(RuntimeError):
    """No keyring, or this device is not in it. Deliberately fatal — never a silent fallback."""


@dataclass
class Ring:
    epochs: dict[int, bytes]
    current: int
    devices: list[bytes] = field(default_factory=list)
    name_key: bytes = b""

    recovery_pub: bytes = b""

    password_pub: bytes = b""

    password_salt: bytes = b""

    #: 🔑 The Argon2id cost the password member was derived AT. Stored because it is an
    #: INPUT to the derivation: a machine that assumed a different cost would derive a different
    #: keypair from the correct password and report it as wrong.
    password_ops: int = 0
    password_mem: int = 0


# ── this device's identity ───────────────────────────────────────────────────────────────────────

def device_key_path() -> Path:
    return private_home_path() / "device.key"


def device_secret_key() -> bytes:
    """This device's X25519 secret, minted once. Same discipline as every other secret we hold: the mode
    rides the creating syscall, and the name is published atomically by `os.link` from a fully-written
    temp file — `O_EXCL` alone publishes an EMPTY path and fills it after, which is the bug a race test
    on the device identity caught.
    """
    path = device_key_path()
    if path.exists():
        sk = path.read_bytes()
        if len(sk) != _KEY_BYTES:
            raise KeyringError(f"{path} is {len(sk)} bytes, not {_KEY_BYTES}. Refusing to mint a "
                               f"replacement: a new identity would lock this device out of its vault.")
        return sk

    private_home()
    sk = os.urandom(_KEY_BYTES)
    # the one staging grammar — mint-once is `os.link` (first writer wins, never a rename over), so this keeps
    # its own create, and a killed mint's leftover is one the sweep can read.
    tmp = partial_path(path)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(sk)
        try:
            os.link(tmp, path)
        except FileExistsError:
            return path.read_bytes()
    finally:
        tmp.unlink(missing_ok=True)
    return sk


def device_public_key() -> bytes:
    """DERIVED from the secret, never stored beside it — one fact, one home."""
    import nacl.bindings as b
    return b.crypto_scalarmult_base(device_secret_key())


_ED25519_PURPOSE = b"engram-dev-sign"


def device_signing_keys() -> tuple[bytes, bytes]:
    """This device's Ed25519 `(public, secret)`, for signing login challenges."""
    import nacl.bindings as b

    from engram.sync import crypto

    seed = crypto.subkey(device_secret_key(), _ED25519_PURPOSE)
    return b.crypto_sign_seed_keypair(seed)          # -> (public 32B, secret 64B)


def device_fingerprint() -> str:
    """The value a human compares across two screens when approving a device."""
    from engram.sync.feed_protocol import device_fingerprint as _fp

    return _fp(device_signing_keys()[0], device_public_key())


# ── the keyring on the transport ─────────────────────────────────────────────────────────────────

def _oid(tp, pub: bytes, vault: str = DEFAULT_VAULT) -> str:
    """One wrapped keyring per (VAULT, device), addressed by an opaque id."""
    import hashlib
    return "k" + hashlib.sha256(b"engram-keyring\x1e" + vault.encode() + b"\x1e" + pub).hexdigest()[:31]


def _dump(ring: Ring) -> bytes:
    return json.dumps({"epochs": {str(k): v.hex() for k, v in ring.epochs.items()},
                       "current": ring.current,
                       "devices": [d.hex() for d in ring.devices],
                       "name_key": ring.name_key.hex(),
                       "recovery_pub": ring.recovery_pub.hex(),
                       "password_pub": ring.password_pub.hex(),
                       "password_salt": ring.password_salt.hex(),
                       "password_ops": ring.password_ops,
                       "password_mem": ring.password_mem}).encode("utf-8")


def _parse(raw: bytes) -> Ring:
    d = json.loads(raw.decode("utf-8"))
    return Ring({int(k): bytes.fromhex(v) for k, v in d["epochs"].items()},
                int(d["current"]), [bytes.fromhex(x) for x in d["devices"]],
                bytes.fromhex(d.get("name_key", "")),
                # `.get` with a default: a ring written before its recovery member was labelled
                # still parses, with no flag day, as for chains. Such a ring simply has no
                # backstop to protect.
                bytes.fromhex(d.get("recovery_pub", "")),
                # Same `.get` stance for the password member: a ring written before it parses
                # unchanged and simply has none.
                bytes.fromhex(d.get("password_pub", "")),
                bytes.fromhex(d.get("password_salt", "")),
                int(d.get("password_ops", 0)), int(d.get("password_mem", 0)))


def _publish(tp, ring: Ring, vault: str = DEFAULT_VAULT) -> None:
    """Seal the keyring to EVERY member. `crypto_box_seal` is anonymous: it needs only the recipient's
    public key, so a device can admit another without either being online together.
    """
    import nacl.bindings as b
    blob = _dump(ring)
    for pub in ring.devices:
        tp.put(_oid(tp, pub, vault), b.crypto_box_seal(blob, pub))


def load(tp, vault: str = DEFAULT_VAULT) -> Ring:
    """This device's view of the keyring, or a refusal that says which case it is."""
    import nacl.bindings as b
    sk = device_secret_key()
    pub = device_public_key()
    wrapped = tp.get(_oid(tp, pub, vault))
    if wrapped is None:
        raise KeyringError(
            "this device is not enrolled in the vault on that transport. Enrol it from a device that "
            "already is: `keyring.enroll(transport, <this device's public key>)`.")
    return _parse(b.crypto_box_seal_open(wrapped, pub, sk))


def ensure(tp, vault: str = DEFAULT_VAULT) -> Ring:
    """The vault's keyring, founding it if this transport has none. The product entrypoint."""
    try:
        return load(tp, vault)
    except KeyringError:
        return create(tp, vault)


def create(tp, vault: str = DEFAULT_VAULT) -> Ring:
    """Found a vault with this device as its first member and one epoch."""
    ring = Ring({0: os.urandom(_KEY_BYTES)}, 0, [device_public_key()], os.urandom(_KEY_BYTES))
    _publish(tp, ring, vault)
    return ring


def found(tp, vault: str = DEFAULT_VAULT, *, phrase_confirmed: bool = False,
          seed: bytes | None = None) -> tuple[Ring, str]:
    """The SIGNUP path. Found a vault and return `(ring, recovery_phrase)`."""
    from engram.sync import recovery

    if not phrase_confirmed:
        raise recovery.PhraseNotConfirmed(
            "refusing to create a vault before the recovery phrase is confirmed saved. "
            "We hold no key material and support has no recovery path: if you lose the phrase and "
            "your enrolled devices, the data is gone and nobody can get it back.")
    seed, phrase = (seed, recovery.encode(seed)) if seed is not None else recovery.new_phrase()
    rec_pub = recovery.public_key(seed)
    ring = Ring({0: os.urandom(_KEY_BYTES)}, 0,
                [device_public_key(), rec_pub], os.urandom(_KEY_BYTES),
                recovery_pub=rec_pub)          # the backstop is IDENTIFIED, not just present
    _publish(tp, ring, vault)
    return ring, phrase


def recover(tp, phrase: str, vault: str = DEFAULT_VAULT) -> Ring:
    """Read the keyring from the recovery phrase alone — the lost-laptop path."""
    import nacl.bindings as b

    from engram.sync import recovery

    seed = recovery.decode(phrase)              # raises BadPhrase on a typo, before any crypto
    pub, sk = recovery.public_key(seed), recovery.secret_key(seed)
    wrapped = tp.get(_oid(tp, pub, vault))
    if wrapped is None:
        raise KeyringError(
            "that recovery phrase is not a member of any vault on this transport. It is valid but "
            "belongs elsewhere — check you are pointing at the right endpoint.")
    return _parse(b.crypto_box_seal_open(wrapped, pub, sk))


def password_member(password: str, salt: bytes, *,
                    opslimit: int = PASSWORD_KDF_OPSLIMIT,
                    memlimit: int = PASSWORD_KDF_MEMLIMIT) -> tuple[bytes, bytes]:
    """Derive the ring member for an account password — `(public, secret)`."""
    import nacl.bindings as b
    from nacl import pwhash

    if not password:
        raise KeyringError("refusing to derive a ring member from an empty password")
    if len(salt) != PASSWORD_SALT_BYTES:
        raise KeyringError(f"the password salt must be {PASSWORD_SALT_BYTES} bytes, got {len(salt)}")
    try:
        material = pwhash.argon2id.kdf(32, password.encode("utf-8"), salt,
                                       opslimit=opslimit, memlimit=memlimit)
    except Exception as exc:            # noqa: BLE001 — libsodium reports "unexpected failure"
        # 🚨 On a machine with 512 MB of memory this was a raw `nacl RuntimeError: Unexpected failure in
        # key derivation` — a user cannot act on that. Argon2id allocates `memlimit` in ONE block, so
        # the overwhelmingly likely cause is that it did not fit, and the refusal must say the number.
        need = memlimit // (1024 * 1024)
        have = available_memory_bytes() // (1024 * 1024)
        raise KeyringError(
            f"could not derive the password key: this profile needs about {need} MiB of free memory "
            f"and this machine reports {have} MiB available. Choose a lighter profile when setting "
            f"the password (`engram sync-device password`), or free some memory. "
            f"({type(exc).__name__})") from exc
    return b.crypto_box_seed_keypair(material)


def set_password(tp, password: str, vault: str = DEFAULT_VAULT, *,
                 profile: dict | None = None, **kdf) -> Ring:
    """Join the account password to the ring as a labelled member. Returns the new ring."""
    ring = load(tp, vault)
    salt = ring.password_salt or os.urandom(PASSWORD_SALT_BYTES)
    # the COST is the user's choice, recorded with the vault so every other machine
    # derives the same key. An explicit `**kdf` still wins (tests use it to stay cheap).
    chosen = profile or recommend_kdf()
    cost = {"opslimit": kdf.pop("opslimit", chosen["opslimit"]),
            "memlimit": kdf.pop("memlimit", chosen["memlimit"])}
    pub, _sk = password_member(password, salt, **cost, **kdf)
    ring.devices = [d for d in ring.devices if d != ring.password_pub]
    if pub not in ring.devices:
        ring.devices.append(pub)
    ring.password_pub, ring.password_salt = pub, salt
    ring.password_ops, ring.password_mem = cost["opslimit"], cost["memlimit"]
    # The salt AND the cost go on the transport PLAINLY first: a machine holding only the password must read it
    # BEFORE it can derive the member that opens the ring. Publishing the ring first would leave a
    # window where the member exists and nothing can find it.
    _put_password_params(tp, salt, cost["opslimit"], cost["memlimit"], vault)
    _publish(tp, ring, vault)
    return ring


def open_with_password(tp, password: str, vault: str = DEFAULT_VAULT, **kdf) -> Ring:
    """Read the keyring using the account password alone — the SECOND-MACHINE path."""
    import nacl.bindings as b

    params = _password_params(tp, vault)
    if params is None:
        raise KeyringError("this vault has no account password set — enrol with your recovery "
                           "phrase, then run `engram sync-device password` to add one.")
    salt, ops, mem = params
    # 🔑 the cost comes FROM THE VAULT, never from a flag the user must remember and
    # re-type identically on every machine. Getting it wrong yields a different key and a "wrong
    # password" message that is a lie.
    cost = {"opslimit": kdf.pop("opslimit", ops), "memlimit": kdf.pop("memlimit", mem)}
    pub, sk = password_member(password, salt, **cost, **kdf)
    wrapped = tp.get(_oid(tp, pub, vault))
    if wrapped is None:
        raise KeyringError("that password does not open this vault.")
    try:
        return _parse(b.crypto_box_seal_open(wrapped, pub, sk))
    except Exception as exc:            # noqa: BLE001 — every open failure is the same answer: no
        # 🔑 A REVOKED member's blob has been overwritten, so this is not merely a wrong password —
        # and the caller must not have to tell a `nacl.TypeError` from a `CryptoError` to learn that
        # the answer is no. One refusal, in our own vocabulary, which is what `KeyringError` is for.
        raise KeyringError(
            "that password does not open this vault — it may have been revoked and rotated. "
            f"({type(exc).__name__})") from exc


def _password_params(tp, vault: str = DEFAULT_VAULT) -> tuple[bytes, int, int] | None:
    """The vault's Argon2id salt, stored PLAINLY beside the ring."""
    raw = tp.get(_params_oid(vault))
    if not raw:
        return None
    try:
        d = json.loads(raw.decode("utf-8"))
        return bytes.fromhex(d["salt"]), int(d["ops"]), int(d["mem"])
    except Exception as exc:           # noqa: BLE001
        raise KeyringError(f"this vault's password parameters are unreadable ({exc}) — enrol with "
                           f"your recovery phrase instead.") from exc


def _params_oid(vault: str) -> str:
    return "s" + hashlib.sha256(f"engram-password-salt-v1:{vault}".encode()).hexdigest()[:31]


def _put_password_params(tp, salt: bytes, ops: int, mem: int, vault: str = DEFAULT_VAULT) -> None:
    """Salt AND cost, PLAINLY beside the ring — both are inputs a password-only machine needs BEFORE it can
    derive anything, so neither can live inside the sealed blob.
    """
    tp.put(_params_oid(vault),
           json.dumps({"salt": salt.hex(), "ops": ops, "mem": mem}).encode("utf-8"))


def enroll(tp, pub: bytes, vault: str = DEFAULT_VAULT, *, ring: Ring | None = None) -> Ring:
    """Admit a device. It receives EVERY epoch, so it can read history written before it existed."""
    ring = load(tp, vault) if ring is None else ring
    if pub not in ring.devices:
        ring.devices.append(pub)
    _publish(tp, ring, vault)
    return ring


def rotate(tp, vault: str = DEFAULT_VAULT) -> Ring:
    """Mint a new epoch. New objects use it; old objects keep opening under their own."""
    ring = load(tp, vault)
    ring.current += 1
    ring.epochs[ring.current] = os.urandom(_KEY_BYTES)
    _publish(tp, ring, vault)
    return ring


def revoke(tp, pub: bytes, vault: str = DEFAULT_VAULT) -> Ring:
    """Remove a device and MINT A NEW EPOCH — the order and the mint are the whole point."""
    ring = load(tp, vault)
    if ring.password_pub and pub == ring.password_pub:
        ring.password_pub, ring.password_salt = b"", b""

    if ring.recovery_pub and pub == ring.recovery_pub:
        raise KeyringError(
            "refusing to revoke the RECOVERY key. It is the backstop that survives every device: if "
            "it could be removed, one compromised machine would permanently destroy your only way "
            "back into this vault. Revoke the device instead.")
    if pub not in ring.devices:
        raise KeyringError("that device is not a member of this vault")
    ring.devices = [d for d in ring.devices if d != pub]
    ring.current += 1
    ring.epochs[ring.current] = os.urandom(_KEY_BYTES)
    _publish(tp, ring, vault)
    try:
        tp.put(_oid(tp, pub, vault), b"")          # overwrite the departed member's blob with nothing
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("sync.keyring", "revoke", exc, advisory=True)
        pass
    return ring
