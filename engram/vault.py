"""Encrypted backups — an off-box-safe snapshot of the store."""
from __future__ import annotations

from engram.paths import partial_path  # the one staging grammar
from engram import portable as _portable_rename

from engram import portable as _portable
import contextlib
import hashlib
import json
import hmac
import os
import secrets
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

_MAGIC = b"ENGRMAC1"


def _mac_key(key_bytes: bytes) -> bytes:
    return hashlib.sha256(key_bytes + b"engram-backup-hmac-v1").digest()


def key_path() -> Path:
    """The master key that decrypts every backup — owner-only from the first byte."""
    from engram import paths
    kd = paths.private_home()           # ONE definition of the 0700 dir, not a copy per caller
    kf = kd / "backup.key"

    if kf.is_symlink():                 # checked BEFORE exists(), which would follow it
        raise RuntimeError(
            f"{kf} is a symlink; refusing to use it as the master key. Engram will not write key "
            f"material through a link, nor adopt a file it does not own. Remove it and retry.")

    if not kf.exists():
        try:
            fd = os.open(kf, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _portable.O_NOFOLLOW, 0o600)
        except FileExistsError as exc:  # lost a race, or a dangling symlink O_EXCL just caught
            raise RuntimeError(
                f"{kf} appeared while Engram was creating it; refusing to overwrite a key that may "
                f"not be ours. Inspect it and retry.") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))   # hex ⇒ no newline to truncate the pass
    elif kf.stat().st_mode & 0o077:
        kf.chmod(0o600)                 # a key an older version created loose — migrate it, don't leave it
    return kf


KEEP_SNAPSHOTS = 3


#: where a store keeps its identity: a dot-file, so sync never ships it (a machine-local artefact never syncs).
STORE_ID_FILE = ".store-id"


def _path_id(path: Path) -> str:
    """The legacy identity: a hash of the resolved path. Still how an identity is FIRST minted, so no
    existing set moves.
    """
    return hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()[:8]


def _read_store_id(root: Path) -> dict | None:
    try:
        rec = json.loads((Path(root) / STORE_ID_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None                                     # silent-ok: absent or unreadable — minted below, never guessed
    return rec if isinstance(rec, dict) and isinstance(rec.get("id"), str) and rec["id"] else None


def _write_store_id(root: Path, ident: str, here: str) -> None:
    try:
        from engram.paths import atomic_write
        atomic_write(Path(root) / STORE_ID_FILE, json.dumps({"id": ident, "path": here}, sort_keys=True), private=True)
    except Exception as exc:                            # noqa: BLE001 — a store we cannot write still has an identity
        from engram import logs as _logs
        _logs.swallowed("vault", "writing the store's identity", exc)


def store_id(store_root: Path) -> str:
    """A short, stable id for THIS store, so its snapshots cannot collide with another's."""
    root = Path(store_root)
    here = str(root.resolve())
    rec = _read_store_id(root)
    if rec is None:
        ident = _path_id(root)
        _write_store_id(root, ident, here)
        return ident
    minted_for = str(rec.get("path") or "")
    if minted_for and minted_for != here:
        other = Path(minted_for)
        twin = _read_store_id(other) if other.exists() else None
        if twin is not None and twin.get("id") == rec["id"] and str(other.resolve()) != here:
            ident = _path_id(root)                      # a copy beside its live original: its own identity
            _write_store_id(root, ident, here)
            return ident
        _write_store_id(root, rec["id"], here)          # moved: the same store, at its new path
    return rec["id"]


def backup_dir(store_root: Path) -> Path:
    """Where THIS store's snapshots live (the base is configurable, the per-store part is not)."""
    from engram import config
    base = config.load(store_root).backup_dir
    root = Path(base).expanduser() if base else Path.home() / "engram-backups"
    return root / store_id(store_root)


def _private_dir(directory: Path) -> Path:
    """Create/keep `directory` owner-only (`0700`), and return it — the perimeter, made real."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    return directory


def _open_private(path: Path) -> int:
    """Open `path` for writing, owner-only FROM THE FIRST BYTE, never following a symlink."""
    return os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | _portable.O_NOFOLLOW, 0o600)


def latest_path(store_root: Path) -> Path:
    """The stable name the off-box pull follows. Rotation must not break that contract."""
    return backup_dir(store_root) / "engram-latest.tar.enc"


def default_out(store_root: Path | None = None) -> Path:
    """The destination for a snapshot of THIS store."""
    if store_root is None:
        raise TypeError("default_out() needs the store it is backing up: a destination that "
                        "ignores the store lets any store overwrite any other's snapshot")
    from datetime import datetime
    directory = backup_dir(store_root)
    while True:
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S.%f")
        candidate = directory / f"engram-{stamp}.tar.enc"
        if not candidate.exists():
            return candidate


def _prune(directory: Path, keep: int = KEEP_SNAPSHOTS) -> list[Path]:
    """Drop the oldest dated snapshots beyond `keep`. Never touches `engram-latest.tar.enc`."""
    dated = sorted(p for p in directory.glob("engram-*.tar.enc") if p.name != "engram-latest.tar.enc")
    dropped = dated[:-keep] if len(dated) > keep else []
    for p in dropped:
        p.unlink(missing_ok=True)
    return dropped


DISK_HEADROOM_MULTIPLE = 2


def _require_disk_headroom(store_root: Path, dest_dir: Path) -> None:
    """Refuse LOUDLY rather than fill the disk. A precondition, not a cleanup."""
    from engram import disk as _disk

    store_bytes = sum(f.stat().st_size for f in Path(store_root).rglob("*") if f.is_file())
    needed = store_bytes * DISK_HEADROOM_MULTIPLE
    free = _disk.free_bytes(dest_dir)          # the ONE gauge, not a second `disk_usage`
    if free < needed:
        raise RuntimeError(
            f"refusing to back up: {free:,} B free on {dest_dir}, but the snapshot needs about "
            f"{needed:,} B ({DISK_HEADROOM_MULTIPLE}x the {store_bytes:,} B store: the new snapshot is staged "
            f"beside the previous one, and `latest` is a full copy where a hard link is impossible). Free some disk space and retry — filling "
            f"the disk would break every other service on this machine, not just Engram.")


@contextlib.contextmanager
def _chains_quiesced(store_root: Path):
    """Hold every chain's writer lock, so the snapshot sees one consistent set of heads."""
    from engram.chain import Chain

    root = Path(store_root)
    paths = [root / "log.jsonl"] + sorted((root / "chains").glob("*.jsonl"))
    with contextlib.ExitStack() as stack:
        for path in paths:
            if path.exists():
                stack.enter_context(Chain(path)._exclusive())
        yield


def _no_lock_files(info: "tarfile.TarInfo") -> "tarfile.TarInfo | None":
    """Leave lock files out of a snapshot. They hold no data — one placeholder byte, recreated on demand —
    and on Windows a lock is MANDATORY: the backup holds every chain's lock while it reads the store, so
    reading the lock files themselves failed with `PermissionError: [Errno 13]` and no backup was ever
    made. On Linux and macOS `flock` is advisory, which is why only Windows showed it.
    """
    return None if info.name.endswith(".lock") else info


def backup(store_root: Path, out_path: Path | None = None, key: Path | None = None) -> Path:
    """Encrypt the store into a DATED snapshot for this store, then point `latest` at it."""
    store_root, key = Path(store_root), key or key_path()
    out_path = Path(out_path) if out_path else default_out(store_root)
    _private_dir(out_path.parent)         # the perimeter is owner-only before anything lands
    _require_disk_headroom(store_root, out_path.parent)   # never fill a shared disk
    staged = partial_path(out_path)       # the one grammar — per writer, so two backups never share a staging file
    mac = hmac.new(_mac_key(key.read_bytes()), digestmod=hashlib.sha256)
    header_len = len(_MAGIC) + mac.digest_size
    try:
        with os.fdopen(_open_private(staged), "wb") as sf:
            sf.write(b"\0" * header_len)
            from engram import osslcompat

            def _sink(chunk: bytes) -> None:
                mac.update(chunk)
                sf.write(chunk)

            enc = osslcompat.Encryptor(key.read_bytes(), _sink)
            try:
                with _chains_quiesced(store_root):
                    _level = {"compresslevel": 6} if sys.version_info >= (3, 12) else {}
                    with tarfile.open(fileobj=enc, mode="w|gz", **_level) as tar:
                        tar.add(store_root, arcname="store", filter=_no_lock_files)
            finally:
                enc.close()                 # PKCS#7 padding and the final block
            sf.flush()
            sf.seek(0)
            sf.write(_MAGIC + mac.digest())   # Encrypt-then-MAC: the MAC covers the ciphertext
        _portable_rename.replace(staged, out_path)   # staged-rename: the MAC is written by SEEKING back, so not chunks; atomic
    finally:
        staged.unlink(missing_ok=True)

    # Only maintain `latest`/rotation for OUR managed directory. An explicit `out_path` means the
    # caller chose the destination, and writing anywhere else as a side effect would be a backup
    # that touches a path nobody asked for.
    if out_path.parent.resolve() == backup_dir(store_root).resolve():
        latest = latest_path(store_root)
        if out_path.resolve() != latest.resolve():
            _point_latest_at(out_path, latest)
        _prune(out_path.parent)
        # the backup directory is neither the store nor the private home, so the slow tick's sweep never reaches
        # it — vault owns it, and sweeps it: a backup killed mid-write (or mid-`latest` swap) leaves a staging file whose
        # writer is gone, and the next backup removes it. `pre-upgrade/` sits inside and is swept with it.
        from engram import partials as _partials
        _partials.sweep(out_path.parent)
    return out_path


def _point_latest_at(snapshot: Path, latest: Path) -> None:
    """Make `latest` a HARD LINK to `snapshot`, atomically; a copy only where a link is impossible."""
    tmp = partial_path(latest)
    tmp.unlink(missing_ok=True)
    try:
        try:
            os.link(snapshot, tmp)
        except OSError as exc:                 # EXDEV / EPERM / ENOTSUP: no hard link here — copy
            from engram import logs as _logs
            _logs.swallowed("vault", f"hard-linking {latest.name} to {snapshot.name}; "
                                     f"writing a full copy instead", exc)
            tmp.unlink(missing_ok=True)
            with open(snapshot, "rb") as src, os.fdopen(_open_private(tmp), "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)   # streamed: never the whole snapshot in memory
        _portable_rename.replace(tmp, latest)   # staged-rename: a HARD LINK to the snapshot (or its copy), not new content
    finally:
        tmp.unlink(missing_ok=True)


def verify(enc_path: Path, key: Path | None = None) -> dict:
    """Round-trip a snapshot: MAC-check, decrypt, extract, count what came back."""
    enc_path, key = Path(enc_path), key or key_path()
    with tempfile.TemporaryDirectory(dir=enc_path.parent) as tmpdir:
        try:
            dest = restore(enc_path, Path(tmpdir), key=key)
        except Exception as exc:                       # noqa: BLE001 — the reason is the report
            from engram import logs as _logs
            _logs.swallowed("vault", "verify", exc, advisory=True)
            return {"ok": False, "path": str(enc_path), "error": str(exc), "pages": 0,
                    "key": str(key)}
        pages = len(list((dest / "store" / "pages").glob("*.md")))
        return {"ok": pages > 0, "path": str(enc_path), "pages": pages, "key": str(key),
                "bytes": enc_path.stat().st_size,
                "error": "" if pages else "restored, but the archive contains no pages"}


def restore(enc_path: Path, dest: Path, key: Path | None = None) -> Path:
    """Decrypt an encrypted snapshot and extract it under `dest`."""
    enc_path, dest, key = Path(enc_path), Path(dest), key or key_path()
    dest.mkdir(parents=True, exist_ok=True)

    # verify the MAC over the ciphertext BEFORE we ever hand bytes to the decryptor. A tampered
    # backup is refused here — it is never decrypted, never extracted, never returned as altered files.
    blob = enc_path.read_bytes()
    if not blob.startswith(_MAGIC) or len(blob) < len(_MAGIC) + 32:
        raise ValueError(f"{enc_path}: not an Engram backup (bad or missing integrity header)")
    mac, ciphertext = blob[len(_MAGIC):len(_MAGIC) + 32], blob[len(_MAGIC) + 32:]
    expected = hmac.new(_mac_key(key.read_bytes()), ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise ValueError(f"{enc_path}: integrity check FAILED — the backup is corrupt or tampered "
                         f"(or the key is wrong); refusing to restore")

    from engram import osslcompat
    plain = osslcompat.DecryptReader(key.read_bytes(), ciphertext)
    with tarfile.open(fileobj=plain, mode="r|*") as tar:
        tar.extractall(dest, filter="data")
    return dest
