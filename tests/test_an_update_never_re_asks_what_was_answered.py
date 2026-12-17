"""An update keeps the answer to the one install question: how projects are told apart."""
from __future__ import annotations

import types

from engram import cli


def _asked(monkeypatch) -> list:
    asked: list = []
    monkeypatch.setattr(cli, "_ask_project_strategy", lambda: asked.append(1) or "repo")
    return asked


def test_a_second_init_keeps_the_first_answer_and_does_not_ask(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    store = tmp_path / "s"
    assert cli.main(["--store", str(store), "init", "--projects", "folder"]) == 0
    asked = _asked(monkeypatch)
    assert cli.main(["--store", str(store), "init"]) == 0          # what the installer runs on an update
    assert asked == [], "the answered question was asked again"
    assert 'project_strategy = "folder"' in (store / "config.toml").read_text(encoding="utf-8")


def test_a_new_store_is_still_asked(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    asked = _asked(monkeypatch)
    assert cli.main(["--store", str(tmp_path / "s"), "init"]) == 0
    assert asked == [1]


def test_an_explicit_choice_still_changes_it(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    store = tmp_path / "s"
    assert cli.main(["--store", str(store), "init", "--projects", "folder"]) == 0
    assert cli.main(["--store", str(store), "init", "--projects", "declared"]) == 0
    assert 'project_strategy = "declared"' in (store / "config.toml").read_text(encoding="utf-8")
