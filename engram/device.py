"""This machine's identity — minted once, never derived."""
import os
from pathlib import Path

from engram.paths import partial_path, private_home, private_home_path

#: 16 bytes. Enough that collision across every machine that will ever run Engram is not a risk worth
#: modelling, and short enough to read in a path and a log line.
ID_BYTES = 16


class IdentityError(RuntimeError):
    """The identity exists but cannot be read. Deliberately fatal — see `device_id`."""


def device_id_path() -> Path:
    """Where the identity lives. Pure: creates nothing (the `private_home_path` split)."""
    return private_home_path() / "device.toml"


def _new_id() -> str:
    """16 CSPRNG bytes as hex. `secrets`, never `random` — `random` is seeded and reproducible."""
    import secrets
    return secrets.token_hex(ID_BYTES)


def _read(path: Path) -> str | None:
    """The recorded id, or None if there is no file yet."""
    if not path.exists():
        return None
    import tomllib
    try:
        ident = tomllib.loads(path.read_text(encoding="utf-8")).get("id")
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise IdentityError(f"{path} exists but cannot be read ({exc!r}). Refusing to mint a new "
                            f"identity: that would fork this machine's chain. Restore or remove it.")
    if not isinstance(ident, str) or len(ident) != ID_BYTES * 2:
        raise IdentityError(f"{path} holds no usable id. Refusing to mint a replacement — see above.")
    return ident


def device_id() -> str:
    """This machine's id, minting it on first use. Stable forever after."""
    path = device_id_path()
    existing = _read(path)
    if existing is not None:
        return existing

    private_home()                                    # 0700, unconditionally re-permissioned
    ident = _new_id()
    # the one staging grammar — mint-once is `os.link` (first writer wins, never a rename over), so this keeps
    # its own create, and a killed mint's leftover is one the sweep can read.
    tmp = partial_path(path)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# This machine's Engram identity. Minted once; it names this device's chain.\n"
                    "# Do NOT copy it to another machine — two boxes sharing an id corrupt the chain.\n"
                    f'id = "{ident}"\n')
        try:
            os.link(tmp, path)
        except FileExistsError:                       # another minter won; adopt its id, never ours
            won = _read(path)
            if won is None:                           # cannot happen benignly; never invent an id
                raise IdentityError(f"{path} appeared and then vanished while minting.")
            return won
    finally:
        tmp.unlink(missing_ok=True)
    return ident
