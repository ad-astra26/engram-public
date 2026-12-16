"""A file engram replaces atomically survives another process reading it at that moment — on Windows
too.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import engram
from engram import portable

PKG = Path(engram.__file__).resolve().parent


def test_no_module_renames_over_a_file_except_through_portable():
    bad = []
    for f in sorted(PKG.rglob("*.py")):
        if f.name == "portable.py":
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "replace"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"):
                bad.append(f"{f.relative_to(PKG.parent)}:{node.lineno}")
    assert not bad, "a rename-over that fails on Windows while a reader holds the file — use portable.replace:\n  " \
        + "\n  ".join(bad)


def test_on_windows_a_briefly_held_target_is_retried_not_failed(tmp_path, monkeypatch):
    src, dst = tmp_path / "new.tmp", tmp_path / "state.json"
    src.write_text("new"), dst.write_text("old")
    real, refusals = portable.os.replace, {"left": 2}

    def held(a, b):
        if refusals["left"]:
            refusals["left"] -= 1
            raise PermissionError(13, "Access is denied")          # what Windows says while a reader holds dst
        return real(a, b)
    monkeypatch.setattr(portable.os, "name", "nt")
    monkeypatch.setattr(portable.os, "replace", held)
    portable.replace(src, dst)
    assert dst.read_text() == "new" and refusals["left"] == 0


def test_a_target_held_for_good_still_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setattr(portable.os, "name", "nt")
    monkeypatch.setattr(portable.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "denied")))
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(PermissionError):
        portable.replace(tmp_path / "a", tmp_path / "b")
