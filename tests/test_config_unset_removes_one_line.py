"""`engram config-unset <key>` removes ONE line of a config file, and a retired key's warning stops."""
import pytest

FILE = '''# how this store behaves
ask_default_k = 7   # more per answer
daemon_background_mode = "idle"

[projects]
alpha = ["/srv/alpha"]   # a person's own note
'''


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    from engram import cli, store as _store
    monkeypatch.setattr(_store, "_PRODUCT_RUN", True, raising=False)
    root = tmp_path / "store"
    assert cli.main(["--store", str(root), "init"]) == 0
    (root / "config.toml").write_text(FILE, encoding="utf-8")
    return root


def _run(root, capsys, *argv):
    from engram import cli
    capsys.readouterr()
    rc = cli.main(["--store", str(root), *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_a_RETIRED_key_is_removed_every_other_byte_stays_and_its_warning_stops(store, capsys):
    assert "retired key 'daemon_background_mode'" in _run(store, capsys, "config-get", "ask_default_k")[2], "the premise"
    rc, out, err = _run(store, capsys, "config-unset", "daemon_background_mode")
    assert rc == 0, err
    assert (store / "config.toml").read_text(encoding="utf-8") == FILE.replace('daemon_background_mode = "idle"\n', "")
    rc, out, err = _run(store, capsys, "config-get", "ask_default_k")
    assert rc == 0 and "7" in out and "retired key" not in err, (out, err)


def test_a_KNOWN_key_goes_back_to_its_default(store, capsys):
    from engram import config
    assert config.load(store).ask_default_k == 7
    assert _run(store, capsys, "config-unset", "ask_default_k")[0] == 0
    assert config.load(store).ask_default_k == config.Config().ask_default_k
    assert "alpha" in (store / "config.toml").read_text(encoding="utf-8"), "another table lost its line"


def test_a_key_the_file_does_not_set_is_refused_and_nothing_is_written(store, capsys):
    rc, _out, err = _run(store, capsys, "config-unset", "disk_floor_mb")
    assert rc == 2 and "disk_floor_mb" in err, err
    assert (store / "config.toml").read_text(encoding="utf-8") == FILE
    rc, _out, err = _run(store, capsys, "config-unset", "alpha")                 # a key of a TABLE is not a top-level key
    assert rc == 2 and (store / "config.toml").read_text(encoding="utf-8") == FILE, err


def test_a_retired_key_in_the_MACHINES_own_file_is_told_and_unset_ends_it(store, tmp_path, capsys):
    """The machine's own file is where a setting of one machine was kept. A retired key there was dropped
    without a word; it is told as the store's is, and `config-unset` removes it there.
    """
    from engram import config
    machine = config.machine_config_path()
    machine.parent.mkdir(parents=True, exist_ok=True)
    machine.write_text('site_origin = "https://example.invalid"\n', encoding="utf-8")
    (store / "config.toml").write_text("ask_default_k = 7\n", encoding="utf-8")
    _rc, _out, err = _run(store, capsys, "config-get", "ask_default_k")
    assert "retired key 'site_origin'" in err and str(machine) in err and "engram config-unset site_origin" in err, err
    rc, out, err = _run(store, capsys, "config-unset", "site_origin")
    assert rc == 0 and str(machine) in out, out + err
    assert "retired key" not in _run(store, capsys, "config-get", "ask_default_k")[2]
