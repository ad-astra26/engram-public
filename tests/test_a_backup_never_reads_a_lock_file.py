"""A backup leaves lock files out, so it works while it holds them — on Windows too."""
from __future__ import annotations

import tarfile

import pytest

pytest.importorskip("cryptography", reason="the `secrets` extra is not installed")

from engram import cli, osslcompat, vault  # noqa: E402


def test_a_backup_of_a_store_with_locked_chains_succeeds_and_holds_no_lock_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    store = tmp_path / "store"
    assert cli.main(["--store", str(store), "init"]) == 0
    assert cli.main(["--store", str(store), "save", "gotcha", "--trap", "a locked chain", "--tell", "t", "--fix", "f"]) == 0
    assert list(store.rglob("*.lock")), "the store has no lock files — this proof would be vacuous"
    snap = vault.backup(store, tmp_path / "snap.tar.enc")          # holds every chain's lock while it reads
    key = vault.key_path().read_bytes()
    blob = snap.read_bytes()[len(vault._MAGIC) + 32:]
    with tarfile.open(fileobj=osslcompat.DecryptReader(key, blob), mode="r|*") as tar:
        names = [m.name for m in tar]
    assert names and not [n for n in names if n.endswith(".lock")], [n for n in names if n.endswith(".lock")]
