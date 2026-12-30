"""The store's FORMAT, who may open it, and the migrations between formats."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Callable

#: The format this engine reads and writes. Bump it ONLY with a registered migration (`MIGRATIONS`) and a new pinned
#: fingerprint (`FINGERPRINTS`): a test fails otherwise.
STORE_FORMAT = 2
FORMAT_FILE = "FORMAT"

#: the page types' shape (kind, folder, version, required fields) each format was released with.
#: A change to that shape without a new format is a silent format change, and the build refuses it.
#: Format 2 changed no page type (its step seals pages, below), so it shares format 1's fingerprint.
FINGERPRINTS: dict[int, str] = {1: "a6470121eb5a8c78", 2: "a6470121eb5a8c78"}

#: `{N: the step that turns a format-N store into format N+1}`, complete from 1 to STORE_FORMAT − 1.
#: A step must be idempotent (running it twice equals running it once), so a step killed half-way is simply re-run.
MIGRATIONS: dict[int, Callable[[Path], str]] = {}


def _seal_pages_saved_unsealed(root: Path) -> str:
    """1 → 2: seal on `log` every page that was never sealed. Before format 2 a page was sealed only by the
    daemon's slow cycle, never at save, so a store whose daemon never ran one holds pages and no `log`
    chain — and `verify_all` expects `log` wherever pages exist. After this step that expectation is
    true of every store, and a `log` chain deleted later is still a fault. The ONE sealer
    (`daemon.seal_changed`), so it is idempotent: a page already sealed at its current bytes is skipped,
    and a second run seals nothing.
    """
    from engram.chain import Chain
    from engram.daemon import seal_changed
    from engram.store import Store
    store = Store(root)
    n = seal_changed(store, Chain(store.log_path))
    return f"sealed {n} page(s) that were saved before a save sealed its page"


MIGRATIONS[1] = _seal_pages_saved_unsealed

#: Commands that run whatever the store's format is: they report it, protect it, change it or remove engram.
ALWAYS_ALLOWED = frozenset({"init", "doctor", "backup", "backup-verify", "restore", "migrate", "update", "uninstall",
                            "store-path", "config", "config-get", "config-set", "release", "dedupe-hooks"})

#: How many pre-upgrade backups are kept.
KEEP_PRE_UPGRADE = 3
PRE_UPGRADE_PREFIX = "engram-pre-upgrade-"
#: Pre-upgrade backups live in their OWN folder: the regular rotation (`vault._prune`, `engram-*.tar.enc`, keep 7)
#: would otherwise count them, delete them, and could make one the regular `latest`.
PRE_UPGRADE_DIR = "pre-upgrade"
#: The details of every migration, one JSON line each; the sealed `store-migrated` event carries the line's hash.
MIGRATIONS_LOG = "migrations.jsonl"


def fingerprint() -> str:
    """The page types' shape, as one short hash: what a page file holds and where it lives — never help
    text.
    """
    from engram import schema
    rows = [{"kind": t.kind, "namespace": t.namespace, "version": t.version,
             "slots": [(s.name, s.required) for s in t.slots]} for t in sorted(schema._TYPES, key=lambda t: t.kind)]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]


#: The first format in which `log` exists wherever pages do — what a store with no FORMAT file is, when its
#: content shows it. A literal, never `STORE_FORMAT`: when format 3 exists, such a store still owes the 2 → 3 step.
SEALED_AT_SAVE_FORMAT = 2


def _format_by_content(root: Path) -> int:
    """A store with NO FORMAT file is the format its CONTENT shows. Format 1 → 2 changed no page type; the
    one difference is that a format-1 store may hold pages and no `log` chain — exactly what
    `chain.verify_all` reads as missing, decided from the same layout (`Store.chain_names`). Such a
    store is format 1 and owes the sealing step; any other is format 2. Two directory checks; nothing is
    written.
    """
    from engram.store import Store
    store = Store(root)
    if store.pages_dir.is_dir() and any(store.pages_dir.glob("*.md")) and "log" not in store.chain_names():
        return 1
    return SEALED_AT_SAVE_FORMAT


def read(root: Path) -> int | None:
    """The store's format: `None` when there is no store; the number in its FORMAT file; and with no FORMAT
    file, the format its content shows (`_format_by_content`).
    """
    root = Path(root)
    if not root.is_dir():
        return None
    f = root / FORMAT_FILE
    if not f.exists():
        return _format_by_content(root)
    try:
        return int(f.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as exc:
        raise ValueError(f"{f} is not a store format number: {exc}") from exc


def write(root: Path, n: int) -> None:
    """Record the store's format — and SEAL it (`store-format` in the `store` chain), so the record is
    tamper-evident and a new store has a verified chain from its first second: `verify-chain` refuses a
    store with no chain at all, which used to read a brand-new store, before the worker's first cycle,
    as a FAULT.
    """
    from engram import paths
    from engram import store as _store
    from engram.chain import Chain
    paths.atomic_write(Path(root) / FORMAT_FILE, f"{n}\n", private=True)
    Chain(_store.Store(root).chain_path("store")).append("store-format", f"format-{n}", json.dumps({"format": n}))


def stamp_created(root: Path) -> None:
    """A store that did not exist before this command and exists now was made by THIS engine: record its
    format. The creator KNOWS the format — that is a fact; `_format_by_content` is an INFERENCE, for a
    store no stamp names: one older than the FORMAT file itself, or one made outside any command.
    Without the stamp, a store a command made before any page was sealed (a `session-open`, then a torn
    0-byte page) read as format 1 and refused `repair`. Never touches a store that already has a FORMAT
    file.
    """
    root = Path(root)
    if root.is_dir() and not (root / FORMAT_FILE).exists():
        write(root, STORE_FORMAT)


def refusal(root: Path, cmd: str | None) -> str | None:
    """Why `cmd` may not run on this store's format, or `None`. The ONE check, made before any command."""
    if not cmd or cmd in ALWAYS_ALLOWED:
        return None
    try:
        fmt = read(root)
    except ValueError as exc:
        return f"engram: {exc} — refusing `{cmd}`. Restore the store from a backup (`engram restore`)."
    if fmt is None or fmt == STORE_FORMAT:
        return None
    if fmt < STORE_FORMAT:
        return (f"engram: this store is format {fmt} and this engram uses format {STORE_FORMAT} — refusing `{cmd}` until "
                f"it is migrated. Run `engram migrate` (it takes a verified backup first).")
    return (f"engram: this store was written by a newer engram (format {fmt}; this one knows up to {STORE_FORMAT}) — "
            f"refusing `{cmd}` so nothing is misread. Run `engram update`.")


def pending(root: Path) -> list[int]:
    fmt = read(root)
    return [] if fmt is None or fmt >= STORE_FORMAT else list(range(fmt, STORE_FORMAT))


def _prune_pre_upgrade(backup_dir: Path) -> list[Path]:
    snaps = sorted(backup_dir.glob(f"{PRE_UPGRADE_PREFIX}*.tar.enc"))
    old = snaps[:-KEEP_PRE_UPGRADE] if len(snaps) > KEEP_PRE_UPGRADE else []
    for p in old:
        p.unlink(missing_ok=True)
    return old


def pre_upgrade_backup(root: Path) -> Path:
    """A verified backup labelled pre-upgrade. Raises when it cannot be made or does not restore."""
    from engram import vault
    out = vault.backup_dir(root) / PRE_UPGRADE_DIR / f"{PRE_UPGRADE_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}.tar.enc"
    path = vault.backup(Path(root), out)
    report = vault.verify(path)
    if not report.get("ok"):
        path.unlink(missing_ok=True)
        raise RuntimeError(f"the pre-upgrade backup does not restore: {report.get('error')}")
    _prune_pre_upgrade(path.parent)
    return path


def migrate(root: Path, *, pre_upgrade: bool = False, say: Callable[[str], None] = print) -> int:
    """`engram migrate` — 0 when the store is current (after migrating it if needed), 1 when a backup or a
    step failed (the store's FORMAT then still names the last COMPLETED step), 3 when the store is newer
    than this engine.
    """
    root = Path(root)
    fmt = read(root)
    if fmt is None:
        say(f"engram migrate: no store at {root} — nothing to migrate")
        return 0
    if fmt > STORE_FORMAT:
        say(f"engram migrate: this store is format {fmt}, newer than this engram (format {STORE_FORMAT}). Refusing — "
            f"install the newer engram (`engram update`), or restore the pre-upgrade backup to go back.")
        return 3
    steps = pending(root)
    if not steps and not pre_upgrade:
        if not (root / FORMAT_FILE).exists():
            write(root, fmt)
        say(f"engram migrate: the store is format {fmt}, current — nothing to do")
        return 0
    try:
        backup = pre_upgrade_backup(root)
    except Exception as exc:                          # silent-ok: said to the user via `say`, and exit 1 reports it
        say(f"engram migrate: REFUSED — the backup taken before any change failed: {exc}. The store is unchanged.")
        return 1
    say(f"engram migrate: verified backup {backup}")
    from engram import store as _store
    from engram.chain import Chain
    chain = Chain(_store.Store(root).chain_path("store"))
    for n in steps:
        step = MIGRATIONS.get(n)
        if step is None:
            say(f"engram migrate: no registered step from format {n} — this engram cannot migrate this store")
            return 1
        try:
            what = step(root)
        except Exception as exc:                      # silent-ok: said via `say`, exit 1; FORMAT names the last good step
            say(f"engram migrate: the step {n} -> {n + 1} FAILED: {exc}. The store is at format {n}; run "
                f"`engram migrate` again to resume, or restore {backup}.")
            return 1
        write(root, n + 1)
        from engram import paths
        from engram.cli import _installed_version
        line = json.dumps({"from": n, "to": n + 1, "engine": _installed_version(), "backup": str(backup),
                           "did": what, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, sort_keys=True)
        with paths.open_private_append(root / MIGRATIONS_LOG) as fh:
            fh.write(line + "\n")
        chain.append("store-migrated", f"format-{n}-to-{n + 1}", line)   # the chain proves the line, unaltered
        say(f"engram migrate: format {n} -> {n + 1}: {what}")
    if not (root / FORMAT_FILE).exists():
        write(root, STORE_FORMAT)
    say(f"engram migrate: the store is format {read(root)}, current")
    return 0


def last_migration(root: Path) -> dict | None:
    """The newest migration, from `migrations.jsonl` (its line is sealed in the `store` chain), for
    `doctor`.
    """
    log = Path(root) / MIGRATIONS_LOG
    if not log.exists():
        return None
    lines = [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    try:
        return json.loads(lines[-1]) if lines else None
    except ValueError:
        return {"error": f"{log} has an unreadable last line"}


def sealed(root: Path) -> tuple[int | None, str | None]:
    """`(the format last SEALED, the last migration SEALED)` from the `store` chain — what the plain files
    are checked against: a FORMAT file or a migrations log that disagrees with its seal was changed
    outside engram.
    """
    import re
    from engram import store as _store
    from engram.chain import Chain
    fmt, migrated = None, None
    # No `exists()` test: a chain is stored per DEVICE beside its legacy path, so `chain_path` itself never exists —
    # `Chain` reads whatever is there and answers [] for a chain with no events.
    for e in Chain(_store.Store(root).chain_path("store")).events():
        if e.kind == "store-format" and (m := re.fullmatch(r"format-(\d+)", e.page)):
            fmt = int(m.group(1))
        elif e.kind == "store-migrated":
            migrated = e.page
    return fmt, migrated
