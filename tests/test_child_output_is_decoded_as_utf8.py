"""Every child process whose output engram reads as TEXT names its encoding."""
from __future__ import annotations

import ast
from pathlib import Path

import engram

PKG = Path(engram.__file__).resolve().parent
CALLS = {"run", "Popen", "check_output", "check_call", "call"}


def _text_calls_without_encoding() -> list[str]:
    bad = []
    for f in sorted(PKG.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name not in CALLS:
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            text = any(isinstance(kw.get(k), ast.Constant) and kw[k].value is True for k in ("text", "universal_newlines"))
            if text and "encoding" not in kw:
                bad.append(f"{f.relative_to(PKG.parent)}:{node.lineno}")
    return bad


def test_every_text_mode_child_names_its_encoding():
    bad = _text_calls_without_encoding()
    assert not bad, ("these read a child's output as text in the SYSTEM code page (cp1250 on a Czech Windows) — pass "
                     "encoding='utf-8', errors='replace':\n  " + "\n  ".join(bad))
