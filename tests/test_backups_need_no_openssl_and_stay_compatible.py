"""Backups are made and restored without the `openssl` program, in the format `openssl enc` reads."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess

import pytest
from _product_store import write_page

pytest.importorskip("cryptography", reason="the `secrets` extra is not installed")

from engram import osslcompat, vault  # noqa: E402

KEY = b"5f2c" * 16


def _encrypt(data: bytes) -> bytes:
    out = io.BytesIO()
    enc = osslcompat.Encryptor(KEY, out.write)
    for i in range(0, len(data), 70_000):
        enc.write(data[i:i + 70_000])
    enc.close()
    return out.getvalue()


def test_a_round_trip_in_process(tmp_path):
    data = os.urandom(2_500_001)
    assert osslcompat.DecryptReader(KEY, _encrypt(data)).read() == data


def test_a_wrong_key_never_yields_the_plaintext():
    """AES-CBC (openssl's `enc` format) has no authentication: a wrong key is noticed only by the PKCS#7
    padding of the last block, which a wrong key leaves random — and ~1 in 256 times random bytes ARE
    valid padding, so the read returns garbage instead of raising. The claim this layer CAN keep is the
    one in the name: never the plaintext. The certain refusal of a wrong key is the backup's MAC,
    checked before any byte is decrypted (`vault`, Encrypt-then-MAC).
    """
    plain = b"secret store bytes" * 1000
    for _ in range(20):                          # 20 fresh salts: whichever outcome each one gives is judged
        ct = _encrypt(plain)
        try:
            got = osslcompat.DecryptReader(b"00" * 32, ct).read()
        except ValueError:
            continue
        assert got != plain, "a wrong key yielded the plaintext"


@pytest.mark.skipif(not shutil.which("openssl"), reason="no openssl to judge compatibility on this machine")
def test_openssl_reads_what_we_write_and_we_read_what_openssl_writes(tmp_path):
    data = os.urandom(1_234_567)
    key = tmp_path / "key"
    key.write_bytes(KEY)
    (tmp_path / "ours.enc").write_bytes(_encrypt(data))
    subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", f"file:{key}",
                    "-in", str(tmp_path / "ours.enc"), "-out", str(tmp_path / "ours.dec")], check=True)
    assert hashlib.sha256((tmp_path / "ours.dec").read_bytes()).digest() == hashlib.sha256(data).digest()
    (tmp_path / "plain").write_bytes(data)
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", f"file:{key}",
                    "-in", str(tmp_path / "plain"), "-out", str(tmp_path / "theirs.enc")], check=True)
    assert osslcompat.DecryptReader(KEY, (tmp_path / "theirs.enc").read_bytes()).read() == data


def test_a_store_backs_up_and_restores_with_no_openssl_on_the_path(tmp_path, monkeypatch):
    store = tmp_path / "store"
    (store / "pages").mkdir(parents=True)
    write_page(store / "pages" / "a.md", "---\nkind: gotcha\n---\nthe page\n", encoding="utf-8")
    key = tmp_path / "backup.key"
    key.write_text("ab" * 32, encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))           # no openssl anywhere
    snap = vault.backup(store, tmp_path / "snap.tar.enc", key=key)
    out = vault.restore(snap, tmp_path / "restored", key=key)
    assert (out / "store" / "pages" / "a.md").read_text(encoding="utf-8").endswith("the page\n")
