"""An upgrade replaces the engine and never silently changes what the engine reads."""
from __future__ import annotations

import json

import pytest

from engram import cli, storefmt

pytest.importorskip("cryptography", reason="the `secrets` extra is not installed")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    root = tmp_path / "store"
    assert cli.main(["--store", str(root), "init"]) == 0
    assert cli.main(["--store", str(root), "save", "gotcha", "--trap", "a kept trap", "--tell", "t", "--fix", "f"]) == 0
    return root


@pytest.fixture
def format_1_store(store):
    """A store at format 1 — what every store before 0.3.6 is. These tests patch the ENGINE to a newer
    format; they meant "the store is older", which held by accident while a new store was stamped 1.
    Written through the engine's own sealed writer, so `doctor` does not read it as a change made
    outside engram.
    """
    storefmt.write(store, 1)
    return store


def _pages(root):
    return {p.name: p.read_bytes() for p in (root / "pages").rglob("*.md")}


def test_the_format_is_pinned_to_the_page_types():
    """change a page type's shape without a new format and its migration — this fails."""
    assert storefmt.fingerprint() == storefmt.FINGERPRINTS[storefmt.STORE_FORMAT], (
        "the page types changed shape without a format bump: bump STORE_FORMAT, register the migration, pin the new "
        "fingerprint")
    assert set(storefmt.FINGERPRINTS) == set(range(1, storefmt.STORE_FORMAT + 1))
    assert set(storefmt.MIGRATIONS) == set(range(1, storefmt.STORE_FORMAT)), "a format has no migration into it"


def test_init_stamps_a_new_store_current_and_an_old_one_format_1(tmp_path, monkeypatch, store):
    """A NEW store is stamped current; a store from before the FORMAT file is stamped what its content
    shows — never current by default, which would skip the migrations it owes. The engine is patched one
    format AHEAD, so "current" and "what it shows" differ.
    """
    import shutil
    assert storefmt.read(store) == storefmt.STORE_FORMAT
    monkeypatch.setattr(storefmt, "STORE_FORMAT", storefmt.SEALED_AT_SAVE_FORMAT + 1)
    monkeypatch.setattr(storefmt, "FINGERPRINTS", {**storefmt.FINGERPRINTS, storefmt.SEALED_AT_SAVE_FORMAT + 1: "x"})
    (store / storefmt.FORMAT_FILE).unlink()                          # pages, and a `log` chain: format 2 by content
    assert cli.main(["--store", str(store), "init"]) == 0
    assert (store / storefmt.FORMAT_FILE).read_text().strip() == str(storefmt.SEALED_AT_SAVE_FORMAT), \
        "an existing store was stamped current instead of what its content shows"
    (store / storefmt.FORMAT_FILE).unlink()
    shutil.rmtree(store / "log")                                    # pages and NO log: a format-1 store
    assert cli.main(["--store", str(store), "init"]) == 0
    assert (store / storefmt.FORMAT_FILE).read_text().strip() == "1"


def test_a_store_with_no_FORMAT_file_is_the_format_its_content_shows(store, capsys):
    """🔴. A store made by code other than `init` has no FORMAT file. Pages with a `log` chain: format 2,
    runs. Pages with NO `log` chain: format 1, the one store that owes the sealing step — still refused
    until migrated.
    """
    import shutil
    (store / storefmt.FORMAT_FILE).unlink()
    assert storefmt.read(store) == storefmt.SEALED_AT_SAVE_FORMAT
    assert cli.main(["--store", str(store), "ask", "kept trap"]) == 0, capsys.readouterr().err
    shutil.rmtree(store / "log")
    assert storefmt.read(store) == 1
    capsys.readouterr()
    assert cli.main(["--store", str(store), "ask", "kept trap"]) == 3
    assert "engram migrate" in capsys.readouterr().err


def test_a_newer_store_is_refused_and_a_hook_never_blocks(store, capsys):
    storefmt.write(store, storefmt.STORE_FORMAT + 1)
    capsys.readouterr()
    assert cli.main(["--store", str(store), "ask", "kept trap"]) == 3
    assert "newer engram" in capsys.readouterr().err
    assert cli.main(["--store", str(store), "session-start"]) == 0, "a hook blocked the session on a format refusal"
    assert cli.main(["--store", str(store), "doctor"]) in (0, 1), "doctor must always run"


def test_an_older_store_is_refused_until_migrated_then_migrated_with_a_backup_sealed_and_logged(format_1_store, monkeypatch,
                                                                                                capsys):
    store = format_1_store
    before = _pages(store)
    monkeypatch.setattr(storefmt, "STORE_FORMAT", 2)
    monkeypatch.setattr(storefmt, "FINGERPRINTS", {1: "x", 2: storefmt.fingerprint()})
    monkeypatch.setattr(storefmt, "MIGRATIONS", {1: lambda r: "nothing to change in pages"})
    capsys.readouterr()
    assert cli.main(["--store", str(store), "ask", "kept trap"]) == 3
    assert "engram migrate" in capsys.readouterr().err

    assert cli.main(["--store", str(store), "migrate"]) == 0
    assert storefmt.read(store) == 2
    assert _pages(store) == before, "a migration that declares no page change changed pages"
    last = storefmt.last_migration(store)
    assert last["from"] == 1 and last["to"] == 2 and last["backup"]
    from pathlib import Path
    assert Path(last["backup"]).exists() and Path(last["backup"]).parent.name == storefmt.PRE_UPGRADE_DIR
    from engram.chain import Chain
    from engram.store import Store
    sealed = [e for e in Chain(Store(store).chain_path("store")).events() if e.kind == "store-migrated"]
    assert len(sealed) == 1 and sealed[0].page == "format-1-to-2"

    assert cli.main(["--store", str(store), "migrate"]) == 0          # idempotent: current, nothing re-run
    assert len([e for e in Chain(Store(store).chain_path("store")).events() if e.kind == "store-migrated"]) == 1
    assert cli.main(["--store", str(store), "ask", "kept trap"]) == 0


def test_a_failed_backup_changes_nothing(format_1_store, monkeypatch):
    store = format_1_store
    monkeypatch.setattr(storefmt, "STORE_FORMAT", 2)
    monkeypatch.setattr(storefmt, "MIGRATIONS", {1: lambda r: "x"})

    def _no_backup(root):
        raise RuntimeError("the disk is full")
    monkeypatch.setattr(storefmt, "pre_upgrade_backup", _no_backup)
    assert cli.main(["--store", str(store), "migrate"]) == 1
    assert storefmt.read(store) == 1 and storefmt.last_migration(store) is None


def test_a_failed_step_leaves_the_store_at_the_last_completed_format(format_1_store, monkeypatch):
    store = format_1_store
    def _boom(root):
        raise RuntimeError("step broke")
    monkeypatch.setattr(storefmt, "STORE_FORMAT", 3)
    monkeypatch.setattr(storefmt, "MIGRATIONS", {1: lambda r: "first step", 2: _boom})
    assert cli.main(["--store", str(store), "migrate"]) == 1
    assert storefmt.read(store) == 2, "the completed step was lost, or the failed one was recorded"


def test_pre_upgrade_backups_are_kept_to_the_last_three(store):
    for _ in range(5):
        storefmt.pre_upgrade_backup(store)
        import time
        time.sleep(1.05)                                              # names carry the second
    from engram import vault
    kept = list((vault.backup_dir(store) / storefmt.PRE_UPGRADE_DIR).glob("*.tar.enc"))
    assert len(kept) == storefmt.KEEP_PRE_UPGRADE, kept
    assert not list(vault.backup_dir(store).glob(f"{storefmt.PRE_UPGRADE_PREFIX}*")), \
        "a pre-upgrade backup landed in the regular rotation"


def test_doctor_says_the_format_and_the_last_migration(format_1_store, monkeypatch, capsys):
    store = format_1_store
    monkeypatch.setattr(storefmt, "STORE_FORMAT", 2)
    monkeypatch.setattr(storefmt, "FINGERPRINTS", {1: "x", 2: storefmt.fingerprint()})
    monkeypatch.setattr(storefmt, "MIGRATIONS", {1: lambda r: "x"})
    from engram import doctor
    mark, text = doctor.store_format(store)
    assert mark == doctor.BAD and "engram migrate" in text
    assert cli.main(["--store", str(store), "migrate"]) == 0
    mark, text = doctor.store_format(store)
    assert mark == doctor.OK and "last migrated" in text and "backup" in text


def test_doctor_names_a_build_whose_page_types_do_not_match_its_format(store, monkeypatch):
    """at run time: an engram whose types changed without a format bump is a build defect."""
    from engram import doctor
    monkeypatch.setattr(storefmt, "FINGERPRINTS", {storefmt.STORE_FORMAT: "0000000000000000"})
    mark, text = doctor.store_format(store)
    assert mark == doctor.BAD and "build defect" in text, text


def test_a_new_store_verifies_at_once_and_a_deleted_chain_still_does_not(store, capsys):
    """A store is sealed from its first second (its FORMAT is sealed), so `verify-chain` passes on a fresh
    store instead of reporting zero chains as a fault — and deleting the chains is still caught.
    """
    import shutil
    from engram.store import Store
    assert cli.main(["--store", str(store), "verify-chain"]) == 0, capsys.readouterr().out
    shutil.rmtree(Store(store).chains_dir)
    assert cli.main(["--store", str(store), "verify-chain"]) == 1, "a store whose chains were deleted verified clean"


def test_doctor_catches_a_format_file_changed_outside_engram(store):
    """The sealed `store-format` record is READ: a FORMAT file edited by hand disagrees with its seal, and
    doctor says so.
    """
    from engram import doctor
    assert doctor.store_format(store)[0] == doctor.OK
    (store / storefmt.FORMAT_FILE).write_text("7\n", encoding="utf-8")       # not through engram: unsealed
    mark, text = doctor.store_format(store)
    assert mark == doctor.BAD and "changed outside engram" in text, text


def test_doctor_catches_a_migrations_log_changed_outside_engram(format_1_store, monkeypatch):
    store = format_1_store
    from engram import doctor
    monkeypatch.setattr(storefmt, "STORE_FORMAT", 2)
    monkeypatch.setattr(storefmt, "FINGERPRINTS", {1: "x", 2: storefmt.fingerprint()})
    monkeypatch.setattr(storefmt, "MIGRATIONS", {1: lambda r: "x"})
    assert cli.main(["--store", str(store), "migrate"]) == 0
    log = store / storefmt.MIGRATIONS_LOG
    log.write_text(log.read_text().replace('"to": 2', '"to": 5'), encoding="utf-8")
    mark, text = doctor.store_format(store)
    assert mark == doctor.BAD and "migrations log" in text, text


def test_a_store_whose_pages_were_never_sealed_is_migrated_and_then_verifies(store, capsys):
    """🔴 Before 0.3.6 a page was sealed by the daemon's slow cycle, never at save; a store whose daemon
    never ran one has pages and NO `log` chain. 0.3.6 expects `log` wherever pages exist, so that
    upgrade read as tampering — on all three OSes in CI. The format-1 → 2 step seals what was never
    sealed; after it, the store verifies, and the step is idempotent. A store whose chains were deleted
    AFTER that is still caught (the test above).
    """
    import shutil
    from engram.chain import Chain
    from engram.store import Store
    if storefmt.STORE_FORMAT < 2:
        pytest.fail("the format is still 1: no step seals a page saved before a save sealed its page")
    shutil.rmtree(store / "log")                   # what a 0.3.5 store with no slow cycle looks like
    storefmt.write(store, 1)
    assert cli.main(["--store", str(store), "verify-chain"]) == 3, "a format-1 store must be refused until migrated"
    capsys.readouterr()
    assert cli.main(["--store", str(store), "migrate"]) == 0, capsys.readouterr().out
    assert storefmt.read(store) == storefmt.STORE_FORMAT
    assert cli.main(["--store", str(store), "verify-chain"]) == 0, capsys.readouterr().out
    log = Chain(Store(store).log_path)
    sealed = {e.page for e in log.events() if e.kind == "verify"}
    assert {p.stem for p in (store / "pages").glob("*.md")} <= sealed, "a page was left unsealed by the migration"
    n = len(log.events())
    assert "sealed 0" in storefmt.MIGRATIONS[1](store), "running the step twice sealed again"
    assert len(log.events()) == n
