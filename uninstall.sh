#!/usr/bin/env sh
set -u
BIN_DIR="${ENGRAM_BIN_DIR:-$HOME/.local/bin}"
ROOT="${ENGRAM_INSTALL_DIR:-$HOME/.local/share/engram}"
say() { printf -- '-> %s\n' "$1"; }

if [ -x "$BIN_DIR/engram" ]; then
  "$BIN_DIR/engram" uninstall || say "engram uninstall reported a problem (above); removing the engine anyway"
elif command -v engram >/dev/null 2>&1; then
  engram uninstall || true
fi
if [ -L "$BIN_DIR/engram" ] || [ -f "$BIN_DIR/engram" ]; then rm -f "$BIN_DIR/engram"; say "removed $BIN_DIR/engram"; fi
for v in "$ROOT"/venv "$ROOT"/venv-*; do [ -d "$v" ] && rm -rf "$v" && say "removed $v"; done
rmdir "$ROOT" 2>/dev/null || true
if command -v pipx >/dev/null 2>&1 && pipx list --short 2>/dev/null | grep -q '^engram-ai-memory'; then
  pipx uninstall engram-ai-memory >/dev/null 2>&1 && say "removed an engram installed with pipx"
fi
say "Engram is removed. Your store and ~/.engram were kept. Restart Claude Code."
