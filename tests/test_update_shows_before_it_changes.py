"""`engram update` shows what changes, flags a store migration from the release's own declaration,
asks, and only then runs the one installer pinned to that release. The network is faked; the
installer call is captured, never run.
"""
from __future__ import annotations

import types

import pytest

from engram import cli, storefmt

CHANGELOG = """# Changelog

## 0.4.0 — the next one
- a thing that changed

## 0.3.0 — the one after yours
- another thing

## 0.2.0 — yours
- old news
"""


@pytest.fixture
def net(monkeypatch):
    fmt = {"value": storefmt.STORE_FORMAT}

    def fetch(url):
        if url == cli.RELEASES_API:
            return '{"tag_name": "v0.4.0"}'
        if url.endswith("CHANGELOG.md"):
            return CHANGELOG
        if url.endswith("engram/storefmt.py"):
            return f"STORE_FORMAT = {fmt['value']}\n"
        raise AssertionError(url)
    monkeypatch.setattr(cli, "_fetch", fetch)
    monkeypatch.setattr(cli, "_installed_version", lambda: "0.2.0")
    monkeypatch.setattr(cli, "_stop_engram_processes", lambda root: [])
    ran: list = []
    monkeypatch.setattr("subprocess.run", lambda *a, **k: ran.append(k.get("env", {})) or types.SimpleNamespace(returncode=0))
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: ran.append(k.get("env", {})))
    return types.SimpleNamespace(fmt=fmt, ran=ran)


def test_check_only_compares(net, tmp_path, capsys):
    assert cli.cmd_update(tmp_path, check=True) == 0
    out = capsys.readouterr().out
    assert "v0.4.0" in out and "newer release is available" in out and net.ran == []


def test_it_shows_every_change_between_the_versions_and_none_before(net, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(isatty=lambda: False))
    assert cli.cmd_update(tmp_path) == 2, "with no terminal and no --yes it must not run"
    out = capsys.readouterr().out
    assert "## 0.4.0" in out and "## 0.3.0" in out and "## 0.2.0" not in out
    assert net.ran == [], "the installer ran without being confirmed"


def test_a_release_that_migrates_the_store_says_so_before_anything_runs(net, tmp_path, capsys):
    net.fmt["value"] = storefmt.STORE_FORMAT + 1
    assert cli.cmd_update(tmp_path, yes=True) == 0
    out = capsys.readouterr().out
    assert "MIGRATES YOUR STORE" in out and "verified backup" in out


def test_confirmed_it_runs_the_installer_pinned_to_the_release(net, tmp_path):
    assert cli.cmd_update(tmp_path, yes=True) == 0
    assert net.ran and net.ran[-1].get("ENGRAM_VERSION") == "v0.4.0", net.ran


def test_a_release_from_before_store_formats_is_format_1(monkeypatch):
    import urllib.error

    def fetch(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(cli, "_fetch", fetch)
    assert cli._release_format("v0.2.0") == 1


def test_a_slow_handshake_is_retried_not_reported_as_unreachable(monkeypatch):
    """"""
    import io
    calls = {"n": 0}

    def flaky(url, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise TimeoutError("_ssl.c:993: The handshake operation timed out")
        return io.BytesIO(b'{"tag_name": "v9.9.9"}')
    monkeypatch.setattr("urllib.request.urlopen", flaky)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert "v9.9.9" in cli._fetch("https://example.invalid/x") and calls["n"] == 3


def test_an_unreachable_github_says_so_and_never_advises_a_downgrade(monkeypatch, tmp_path, capsys):
    def down(url):
        raise TimeoutError("timed out")
    monkeypatch.setattr(cli, "_fetch", down)
    assert cli.cmd_update(tmp_path, check=True) == 1
    out = capsys.readouterr().out
    assert "connection" in out and "--to" not in out, out


def test_unreadable_release_notes_never_block_a_confirmed_update(net, tmp_path, capsys, monkeypatch):
    real = cli._fetch

    def notes_down(url):
        if url.endswith("CHANGELOG.md"):
            raise TimeoutError("timed out")
        return real(url)
    monkeypatch.setattr(cli, "_fetch", notes_down)
    assert cli.cmd_update(tmp_path, yes=True) == 0
    assert "could not read" in capsys.readouterr().out and net.ran, "the update was blocked by its release notes"
