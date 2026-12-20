"""`engram config-set` changes ONE key and nothing else."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest

from engram import cli, config

CONFIG = '''# engram store config — HOW this store behaves.
backup_dir = "/srv/backups"   # on the attached volume, because the root disk is small
ask_default_k = 5   # measured: 7 of 30 misses sat at rank 4-5

# How cross-session THREADS are assembled — a comment that explains a setting.
[projects]
# each project is a LIST of the repos that belong to it
alpha = ["https://github.com/owner/alpha.git", "/srv/work/alpha"]
beta = ["https://github.com/owner/beta.git"]

[custom]
ask_default_k = 99   # a same-named key inside a table is a different key
'''


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    root = tmp_path / "store"
    assert cli.main(["--store", str(root), "init"]) == 0
    (root / "config.toml").write_text(CONFIG, encoding="utf-8")
    return root


def _set(root, key, value):
    return cli.main(["--store", str(root), "config-set", key, value])


def test_config_set_changes_exactly_one_line_and_keeps_its_comment(store):
    """🔴 Byte-identical except the one value: comments, the `[projects]` lists and the table's same-named
    key stay.
    """
    assert _set(store, "ask_default_k", "7") == 0
    after = (store / "config.toml").read_text(encoding="utf-8")
    assert after == CONFIG.replace("ask_default_k = 5   # measured", "ask_default_k = 7   # measured"), after
    data = tomllib.loads(after)
    assert data["projects"]["alpha"] == ["https://github.com/owner/alpha.git", "/srv/work/alpha"]
    assert data["custom"]["ask_default_k"] == 99


def test_a_new_key_lands_at_the_top_level_never_inside_the_last_table(store):
    """🔴 Appending after `[custom]` would put the key IN that table, where `load` never reads it."""
    assert _set(store, "disk_floor_mb", "4096") == 0
    data = tomllib.loads((store / "config.toml").read_text(encoding="utf-8"))
    assert data["disk_floor_mb"] == 4096
    assert "disk_floor_mb" not in data["custom"]
    assert config.load(store).disk_floor_mb == 4096


def test_the_editor_refuses_an_edit_that_would_change_another_value(tmp_path):
    """🔴 The guard that makes the CLASS impossible: the result must parse, hold the new value, and leave
    every other key equal — or nothing is written. Here the result PARSES: the only `backup_dir = …`
    line is the text INSIDE another key's multi-line string, so a line edit would rewrite `site_origin`
    and leave `backup_dir` unset. Only comparing every other value catches that (a case that merely
    fails to parse is caught before the guard).
    """
    path = tmp_path / "config.toml"
    text = 'site_origin = """\nbackup_dir = "/srv/a"\n"""\nask_default_k = 5\n'
    path.write_text(text, encoding="utf-8")
    with pytest.raises(config.ConfigEditRefused):
        config.edit_key(path, "backup_dir", "/srv/b")
    assert path.read_text(encoding="utf-8") == text, "a refused edit still changed the file"


def test_a_failed_write_leaves_the_old_file_whole(store, monkeypatch):
    """🔴 Atomic: the new text is written beside the file and renamed over it. A failure before the rename
    leaves the old file exactly as it was — never empty, never half-written.
    """
    def _boom(*a, **k):
        raise OSError("the disk filled at the rename")
    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError):
        config.edit_key(store / "config.toml", "ask_default_k", 7)
    assert (store / "config.toml").read_text(encoding="utf-8") == CONFIG


def test_the_machine_setter_edits_its_top_level_key_not_a_same_named_one_in_a_table(tmp_path, monkeypatch):
    """🔴 `set_machine_value` matched the key in ANY table and dropped the line's comment; it is the same
    editor now.
    """
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    path = config.machine_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[wiring]\nstore = "/elsewhere"   # a table key\n', encoding="utf-8")
    config.set_machine_value("store", "/srv/store")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["store"] == "/srv/store" and data["wiring"]["store"] == "/elsewhere", data
    assert "# a table key" in path.read_text(encoding="utf-8")


def test_doctor_names_a_project_list_an_old_config_set_turned_into_a_string_and_repair_restores_it(store, capsys):
    """🔴 The damage already done: a `[projects]` value that is EXACTLY a Python list of strings, as text.
    Doctor names it; `engram repair` restores the list; anything else is left alone.
    """
    damaged = CONFIG.replace('beta = ["https://github.com/owner/beta.git"]',
                             '''beta = "['https://github.com/owner/beta.git']"''')
    (store / "config.toml").write_text(damaged, encoding="utf-8")
    from engram import doctor
    mark, text = doctor.config_projects(store)
    assert mark == doctor.BAD and "beta" in text and "engram repair" in text, (mark, text)
    assert cli.main(["--store", str(store), "repair"]) == 0
    assert tomllib.loads((store / "config.toml").read_text(encoding="utf-8"))["projects"]["beta"] == [
        "https://github.com/owner/beta.git"]
    assert (store / "config.toml").read_text(encoding="utf-8") == CONFIG
    mark, _ = doctor.config_projects(store)
    assert mark == doctor.OK
