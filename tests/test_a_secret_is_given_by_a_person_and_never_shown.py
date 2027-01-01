"""`engram secret`: a person gives the value, a program uses it, nobody is shown it."""
from __future__ import annotations

import io
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from engram import authoring, cli, mcp_server, schema, secrets_at_rest
from engram.store import Store

VALUE = "Zq7-made-up-Value-9931"
OTHER = "Kp3-other-made-up-4410"


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    r = tmp_path / "store"
    assert cli.main(["--store", str(r), "init"]) == 0
    return r


def _add(root, monkeypatch, name: str, value: str, *more: str) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(value + "\n"))
    return cli.main(["--store", str(root), "secret", "add", name, *more])


def _run(root, *what: str) -> int:
    return cli.main(["--store", str(root), "secret", "run", *what])


PRINT = "import os,sys; v=os.environ['SHOP_MAIL']; print('got', len(v), v, flush=True); print('err', v, file=sys.stderr)"


def test_a_value_goes_in_by_stdin_and_out_to_one_program_and_is_never_printed(root, monkeypatch, capfd):
    """🔴 THE CLAIM: no byte on disk, no answer and no output of the program shows it; the program has it."""
    assert _add(root, monkeypatch, "shop-mail", VALUE, "--about", "the shop's mail password") == 0
    for p in root.rglob("*"):
        assert not p.is_file() or VALUE.encode() not in p.read_bytes(), f"{p} holds the value in plain text"
    assert cli.main(["--store", str(root), "secret", "list"]) == 0
    assert _run(root, "shop-mail", "--", sys.executable, "-c", PRINT) == 0
    out, err = capfd.readouterr()
    assert f"got {len(VALUE)} " in out, f"the program did not get the value:\n{out}{err}"
    assert "shop-mail" in out and "the shop's mail password" in out, "the list names neither the secret nor its use"
    assert VALUE not in out + err, "a value was shown"


def test_a_program_gets_only_the_secrets_it_names_and_its_exit_code_comes_back(root, monkeypatch, capfd):
    assert _add(root, monkeypatch, "db", VALUE) == 0 and _add(root, monkeypatch, "a-db-test", OTHER) == 0
    code = f"import os,sys; sys.exit(7 if os.environ.get('PGPASSWORD')=={VALUE!r} and 'A_DB_TEST' not in os.environ else 1)"
    assert _run(root, "PGPASSWORD=db", "--", sys.executable, "-c", code) == 7, "the wrong secret, or one too many"
    assert _run(root, "no-such", "--", sys.executable, "-c", "print('ran')") == 2
    assert "ran" not in capfd.readouterr().out, "the program ran without its secret"


def test_the_agents_doors_take_no_secret(root, monkeypatch, capsys):
    """🔴 The save tool does not offer the kind, and every door a value could be passed through says where
    to go.
    """
    assert "secret" not in mcp_server.ENGRAM_SAVE_TOOL["inputSchema"]["properties"]["kind"]["enum"]
    assert "secret" in schema.TYPES and "secret" not in schema.derived_views(), "the kind must stay a page of its own"
    text, failed = mcp_server._call_tool(root, "engram_save",
                                         {"kind": "secret", "slots": {"id": "x", "ask": "q", "value": VALUE}})
    assert failed and "engram secret add" in text and VALUE not in text
    with pytest.raises(ValueError, match="engram secret add"):
        authoring.save_typed(root, "secret", {"id": "x", "ask": "q", "value": VALUE}, project="p", writer="operator")
    assert _add(root, monkeypatch, "shop-mail", VALUE) == 0
    with pytest.raises(ValueError, match="engram secret add"):
        authoring.extend_page(root, "secret-shop-mail", {"value": OTHER})
    capsys.readouterr()
    for argv in (["secret-reveal", "shop-mail"], ["save", "secret", "--id", "x", "--value", VALUE]):
        assert cli.main(["--store", str(root), *argv]) == 2
        said = "".join(capsys.readouterr())
        assert "engram secret" in said and VALUE not in said, said


def test_a_second_value_replaces_the_first_only_when_asked(root, monkeypatch, capfd):
    assert _add(root, monkeypatch, "shop-mail", VALUE) == 0
    assert _add(root, monkeypatch, "shop-mail", OTHER) == 2, "a stored value was replaced without a word"
    assert secrets_at_rest.value_of(root, "shop-mail") == VALUE
    assert _add(root, monkeypatch, "shop-mail", OTHER, "--replace") == 0
    assert secrets_at_rest.value_of(root, "shop-mail") == OTHER
    assert len(list(Store(root).pages_dir.glob("secret-*.md"))) == 1, "the old value is still on disk"
    assert _add(root, monkeypatch, "shop_mail", VALUE) == 2, "two names, one variable: one would hide the other"
    assert cli.main(["--store", str(root), "secret", "remove", "shop-mail", "--yes"]) == 0
    assert not secrets_at_rest.stored(root) and not [p for p in root.rglob("*.md") if secrets_at_rest.PREFIX in p.read_text()]


def test_a_missing_key_is_said_and_never_made_again(root, monkeypatch, capfd):
    """🔴 A new key beside secrets the old one sealed: two locks in one store, and the old key's return is
    refused.
    """
    assert _add(root, monkeypatch, "shop-mail", VALUE) == 0
    key = secrets_at_rest.key_path()
    kept = key.read_bytes()
    key.unlink()
    assert _run(root, "shop-mail", "--", sys.executable, "-c", "print('ran')") == 3
    assert _add(root, monkeypatch, "second", OTHER) == 3
    assert not key.exists(), "a new key was made beside secrets it cannot open"
    assert str(key) in capfd.readouterr().err
    key.write_bytes(kept)
    assert secrets_at_rest.value_of(root, "shop-mail") == VALUE


def test_a_program_cannot_take_a_secret_to_the_clipboard(root, monkeypatch, capfd):
    assert _add(root, monkeypatch, "shop-mail", VALUE) == 0
    assert cli.main(["--store", str(root), "secret", "copy", "shop-mail"]) == 2
    out, err = capfd.readouterr()
    assert VALUE not in out + err and "secret run" in err


def test_a_secret_saved_by_an_older_version_still_works(root, monkeypatch, capfd):
    """Its page carries no `secret-` prefix and its name may hold anything."""
    from _product_store import write_page
    write_page(Store(root).pages_dir / "old-one.md", schema.render(
        "secret", {"id": "VPS2 sudo", "ask": "the sudo password", "value": secrets_at_rest.seal(VALUE)},
        name="old-one", projects=["p"], created=date.today().isoformat()))
    Store(root).build_index()
    assert secrets_at_rest.value_of(root, "VPS2 sudo") == VALUE
    assert _run(root, "OLD=VPS2 sudo", "--", sys.executable, "-c", f"import os,sys; sys.exit(os.environ['OLD']!={VALUE!r})") == 0


def test_adding_a_secret_never_takes_another_page_or_another_secret(root, monkeypatch, capsys):
    """🔴 The page's name was made from the secret's name and written over whatever stood there."""
    from _product_store import write_page
    other = Store(root).pages_dir / "secret-shop-mail.md"
    write_page(other, "---\nname: secret-shop-mail\nkind: infra\nprojects: [p]\n---\nit lives on host x\n")
    assert _add(root, monkeypatch, "shop-mail", "Mine-Val 11") == 0
    assert "host x" in other.read_text(encoding="utf-8") and secrets_at_rest.value_of(root, "shop-mail") == "Mine-Val 11"
    assert _add(root, monkeypatch, "second", "Second-Val 2") == 0
    Store(root).index_path_for("secrets").unlink(missing_ok=True)
    from engram import pending
    pending.path(root).unlink(missing_ok=True)
    assert _add(root, monkeypatch, "second", "Third-Val 3") == 2, "stored already, also when the index is gone"
    assert secrets_at_rest.value_of(root, "second") == "Second-Val 2"


def test_a_value_that_looks_encrypted_is_encrypted(root, monkeypatch):
    assert _add(root, monkeypatch, "app", "enc:v1:MyReal-Passw0rd") == 0
    assert "MyReal" not in secrets_at_rest.find(root, "app").page.read_text(encoding="utf-8")
    assert secrets_at_rest.value_of(root, "app") == "enc:v1:MyReal-Passw0rd"


def test_a_lost_key_is_not_made_again_by_another_store(root, tmp_path, monkeypatch, capsys):
    assert _add(root, monkeypatch, "one", "First-Val 1") == 0
    secrets_at_rest.key_path().unlink()
    second = tmp_path / "second"
    assert cli.main(["--store", str(second), "init"]) == 0
    assert _add(second, monkeypatch, "two", "Second-Val 2") == 3 and not secrets_at_rest.key_path().exists()


def test_a_value_on_the_command_line_is_refused_and_not_repeated(root, capsys):
    for typed in (["Typed-Val 9"], ["--value", "Typed-Val 9"], ["--password=Typed-Val 9"], ["--about", "mail", "Typed-Val 9"]):
        assert cli.main(["--store", str(root), "secret", "add", "shop", *typed]) == 2
        out = capsys.readouterr()
        assert "Typed-Val" not in out.out + out.err and "engram secret add" in out.err, typed


def test_a_name_is_refused_only_for_a_variable_every_program_reads(root, monkeypatch):
    assert _add(root, monkeypatch, "ldap-admin", "First-Val 1") == 0 and _add(root, monkeypatch, "python-registry", "Second-Val 2") == 0
    assert _add(root, monkeypatch, "path", "Third-Val 3") == 2


def test_a_reader_that_stops_reading_ends_the_program_quietly(tmp_path):
    """🔴 `engram secret run x -- yes | head -1` hung for ever: nobody emptied the program's pipe any more."""
    endless = "import os, threading; alarm = threading.Timer(15, os._exit, [9]); alarm.daemon = True; alarm.start()\nwhile True: print(1)"
    code = f"import os, sys; from engram import secret_use; os._exit(secret_use.run([sys.executable, '-c', {endless!r}], {{'A': 'Some-Val 1'}}))"
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1])})
    p.stdout.readline()
    p.stdout.close()
    err = p.stderr.read().decode()
    assert p.wait(timeout=30) != 9, "the program ran until its own alarm: nobody had closed its pipe"
    assert "secret_use.py" not in err, err


def test_a_value_that_begins_with_another_is_masked_whole():
    from engram import secret_use

    class _Pieces:
        def __init__(self, *pieces): self.left = list(pieces)
        def read1(self, _n): return self.left.pop(0) if self.left else b""

    out = io.BytesIO()
    secret_use._mask(_Pieces(b"a Base-Val1", b"-EXTRA9 b Base-Val1 c"), out, [b"Base-Val1-EXTRA9", b"Base-Val1"])
    assert out.getvalue() == b"a [stored secret] b [stored secret] c"
