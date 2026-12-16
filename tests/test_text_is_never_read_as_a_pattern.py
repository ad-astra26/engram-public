"""Text engram writes is inserted LITERALLY — never parsed as an `re.sub` replacement, and paths
written to TOML are escaped.
"""
from __future__ import annotations

import ast
from pathlib import Path

import engram
from engram import config

PKG = Path(engram.__file__).resolve().parent


def test_no_sub_takes_computed_text_as_its_replacement():
    bad = []
    for f in sorted(PKG.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        functions = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("sub", "subn")):
                continue
            idx = 1 if isinstance(node.func.value, ast.Name) and node.func.value.id == "re" else 0
            if len(node.args) <= idx:
                continue
            repl = node.args[idx]
            if isinstance(repl, (ast.Constant, ast.Lambda)) or (isinstance(repl, ast.Name) and repl.id in functions):
                continue
            bad.append(f"{f.relative_to(PKG.parent)}:{node.lineno}: {ast.unparse(repl)[:60]}")
    assert not bad, "computed text used as a replacement is parsed for escapes — pass `lambda _m: text`:\n  " + "\n  ".join(bad)


def test_a_windows_store_path_round_trips_through_the_machine_config(tmp_path):
    cfg = tmp_path / "config.toml"
    win = Path("C:\\Users\\noname\\.engram\\store")
    config.set_configured_store(win, cfg)
    config.set_configured_store(win, cfg)                 # the SECOND write: an existing key replaced
    assert config.configured_store(cfg) is not None and str(config.configured_store(cfg)) == str(win), cfg.read_text()
