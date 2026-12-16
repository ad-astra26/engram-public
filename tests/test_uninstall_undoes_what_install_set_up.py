"""`engram uninstall` undoes what `engram init` set up to keep the worker alive — and keeps the store."""
from __future__ import annotations

import os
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
