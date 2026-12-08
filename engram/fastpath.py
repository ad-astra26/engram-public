"""The console entrypoint — `engram` as `pyproject.toml` declares it, and what every release shim
imports.
"""
from __future__ import annotations

import sys


def main(argv: "list[str] | None" = None) -> int:
    from engram import portable
    portable.utf8_stdio()                       # before anything prints: a legacy console must degrade, not crash
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["session-ending"]:
        from engram import endings
        endings.write_request(sys.stdin.read() if not sys.stdin.isatty() else "{}")
        return 0
    from engram.cli import main as _real
    return _real(args)
