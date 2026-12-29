"""`engram uninstall` undoes what `engram init` set up to keep the worker alive — and keeps the store."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from engram import persist


def test_the_windows_task_runs_on_battery_windowless_and_one_at_a_time(tmp_path):
    """The defaults `schtasks /Create` would give are wrong for a laptop: no start on battery, a window
    each run.
    """
    interp = tmp_path / "python.exe"
    interp.write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    xml = persist.windows_task_xml(tmp_path / "store", str(interp))
    assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in xml
    assert "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>" in xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml
    assert "<Interval>PT5M</Interval>" in xml
    assert "pythonw.exe</Command>" in xml, "the task must run the windowless interpreter"
    assert "watchdog</Arguments>" in xml and str((tmp_path / "store").resolve()) in xml
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml, "never elevated"


@pytest.mark.skipif(os.name == "nt", reason="the systemd/cron branch; on Windows uninstall removes the Scheduled Task")
def test_uninstall_removes_the_unit_and_the_cron_line_and_nothing_else(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    (units / "engram.service").write_text("[Unit]\n")
    (units / "other.service").write_text("[Unit]\n")
    crontab = {"text": f"0 * * * * backup.sh\n*/5 * * * * engram watchdog  {persist.WATCHDOG_MARKER}\n"}
    calls: list = []
    done = persist.uninstall(tmp_path / "store", run=lambda *a, **k: calls.append(a[0]),
                             read_crontab=lambda: crontab["text"],
                             write_crontab=lambda t: crontab.update(text=t), unit_dir=units)
    assert not (units / "engram.service").exists() and (units / "other.service").exists()
    assert persist.WATCHDOG_MARKER not in crontab["text"] and "backup.sh" in crontab["text"]
    assert len(done) == 2, done
    assert all(c[0] in ("systemctl",) for c in calls), f"only the injected runner may be called: {calls}"


@pytest.mark.skipif(os.name == "nt", reason="the systemd/cron branch; on Windows uninstall removes the Scheduled Task")
def test_uninstall_on_a_machine_with_nothing_installed_says_nothing(tmp_path):
    done = persist.uninstall(tmp_path / "store", run=lambda *a, **k: None, read_crontab=lambda: "",
                             write_crontab=lambda t: None, unit_dir=tmp_path / "none")
    assert done == []


def test_plain_uninstall_keeps_the_store(tmp_path, monkeypatch, capsys):
    """The store is the user's data: plain `engram uninstall` detaches and never deletes it."""
    from engram import cli
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    store = tmp_path / "store"
    cli.main(["--store", str(store), "init"])
    monkeypatch.setattr(persist, "uninstall", lambda root, **k: ["removed the test supervisor"])
    monkeypatch.setattr("shutil.which", lambda name: None)               # no `claude` to call
    capsys.readouterr()
    assert cli.main(["--store", str(store), "uninstall"]) == 0
    out = capsys.readouterr().out
    assert store.exists() and any(store.joinpath("pages").iterdir()) is not None
    assert "removed the test supervisor" in out and "store was kept" in out, out


REPO = Path(__file__).resolve().parents[2] if (Path(__file__).resolve().parents[1].name == "tests") else Path(__file__).resolve().parents[1]
ENGINE_LINE = "To remove the engine too"


def test_the_line_about_removing_the_engine_is_for_a_PERSON_never_for_the_script_that_removes_it(tmp_path, monkeypatch, capsys):
    """A stranger ran the uninstall script and read, in the middle of it, *"To remove the engine too, run
    the uninstall command for your system"*: the command they were running. A person who types `engram
    uninstall` is still told; the script says it is the caller, and is not.
    """
    from engram import cli
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    monkeypatch.delenv(cli.UNINSTALL_SCRIPT_ENV, raising=False)
    store = tmp_path / "store"
    cli.main(["--store", str(store), "init"])
    monkeypatch.setattr(persist, "uninstall", lambda root, **k: [])
    monkeypatch.setattr("shutil.which", lambda name: None)               # no `claude` to call
    capsys.readouterr()
    assert cli.main(["--store", str(store), "uninstall"]) == 0
    assert ENGINE_LINE in capsys.readouterr().out, "the control: a person who types it is told how to remove the engine"
    monkeypatch.setenv(cli.UNINSTALL_SCRIPT_ENV, "1")
    assert cli.main(["--store", str(store), "uninstall"]) == 0
    out = capsys.readouterr().out
    assert ENGINE_LINE not in out, f"the script that removes the engine is told to go and remove it:\n{out}"
    assert "store was kept" in out, out


@pytest.mark.skipif(os.name == "nt", reason="uninstall.sh is the Linux and macOS script")
def test_the_unix_uninstall_script_SAYS_it_is_the_caller(tmp_path):
    """🔌 The script itself is run, on a home of its own, with a stand-in `engram` that writes down what it
    was told. Its PATH holds only the four tools the script needs, so it can reach no real engram and no
    `pipx`.
    """
    from engram import cli
    home, bindir, tools = tmp_path / "home", tmp_path / "bin", tmp_path / "tools"
    for d in (home, bindir, tools):
        d.mkdir()
    for tool in ("rm", "sed", "grep", "rmdir"):
        (tools / tool).symlink_to(shutil.which(tool))
    seen = tmp_path / "seen"
    (bindir / "engram").write_text(f'#!/bin/sh\nprintf "%s %s" "$1" "${{{cli.UNINSTALL_SCRIPT_ENV}:-unset}}" > "{seen}"\n', encoding="utf-8")
    (bindir / "engram").chmod(0o755)
    env = {"HOME": str(home), "PATH": str(tools), "ENGRAM_BIN_DIR": str(bindir), "ENGRAM_INSTALL_DIR": str(tmp_path / "root")}
    got = subprocess.run([shutil.which("sh"), str(REPO / "uninstall.sh")], env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=60)
    assert got.returncode == 0 and seen.exists(), (got.returncode, got.stdout, got.stderr)
    assert seen.read_text(encoding="utf-8") == "uninstall 1", f"engram was not told the script is the caller: {seen.read_text(encoding='utf-8')!r}"
    assert not (bindir / "engram").exists(), "the premise: the script went on and removed the engine"


def test_the_windows_uninstall_script_SAYS_it_is_the_caller_and_leaves_the_window_as_it_was():
    """The Windows script cannot be run here, so this reads it: the variable is set before the first call
    of `engram uninstall` and taken away after the last, because piped into `iex` it runs in the
    person's own window.
    """
    from engram import cli
    code = "\n".join(ln for ln in (REPO / "uninstall.ps1").read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#"))
    setting, clearing = f"$env:{cli.UNINSTALL_SCRIPT_ENV} = '1'", f"Remove-Item Env:{cli.UNINSTALL_SCRIPT_ENV}"
    assert setting in code and clearing in code, "uninstall.ps1 does not tell engram it is the caller"
    calls = [i for i in range(len(code)) if code.startswith(" uninstall", i) and "engram" in code[max(0, i - 12):i]]
    assert calls, "the premise: the script calls `engram uninstall`"
    assert code.index(setting) < calls[0] and code.index(clearing) > calls[-1]


DELETE_LINE = "--delete-all"
LAST_WORDS = "Deleting those folders deletes it."


def test_the_script_is_not_told_to_run_a_command_of_the_engine_it_REMOVES_next(tmp_path, monkeypatch, capsys):
    """*"To also delete your store …: engram uninstall --delete-all --confirm DELETE"* was printed to the
    uninstall script seconds before it removed `engram`: an instruction nobody can follow. A person who
    types the command alone still reads it (the control).
    """
    from engram import cli
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    monkeypatch.delenv(cli.UNINSTALL_SCRIPT_ENV, raising=False)
    store = tmp_path / "store"
    cli.main(["--store", str(store), "init"])
    monkeypatch.setattr(persist, "uninstall", lambda root, **k: [])
    monkeypatch.setattr("shutil.which", lambda name: None)               # no `claude` to call
    capsys.readouterr()
    assert cli.main(["--store", str(store), "uninstall"]) == 0
    assert DELETE_LINE in capsys.readouterr().out, "the control: a person who types it is told how to delete the store"
    monkeypatch.setenv(cli.UNINSTALL_SCRIPT_ENV, "1")
    assert cli.main(["--store", str(store), "uninstall"]) == 0
    out = capsys.readouterr().out
    assert DELETE_LINE not in out, f"the script is told to run a command of the engine it removes next:\n{out}"
    assert f"store was kept: {store.resolve()}" in out, f"the script's last words point at this line:\n{out}"


@pytest.mark.parametrize("script", ["uninstall.sh", "uninstall.ps1"])
def test_each_uninstall_script_ENDS_by_saying_how_the_kept_data_is_deleted(script):
    """With the engine gone, what is left is folders. The script's last line names them and says that
    deleting them deletes the data, which is the only instruction still true at that moment.
    """
    last = [ln for ln in (REPO / script).read_text(encoding="utf-8").splitlines() if "Engram is removed." in ln]
    assert len(last) == 1, f"the premise: {script} has one closing line"
    for words in ("named above", "~/.engram", "~/engram-backups", LAST_WORDS):
        assert words in last[0], f"{script}'s closing line does not say {words!r}: {last[0]}"
    assert DELETE_LINE not in last[0]
