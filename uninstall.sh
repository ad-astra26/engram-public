#!/usr/bin/env sh
set -u
BIN_DIR="${ENGRAM_BIN_DIR:-$HOME/.local/bin}"
ROOT="${ENGRAM_INSTALL_DIR:-$HOME/.local/share/engram}"
say() { printf -- '-> %s\n' "$1"; }

if [ -x "$BIN_DIR/engram" ]; then
  ENGRAM_UNINSTALL_SCRIPT=1 "$BIN_DIR/engram" uninstall || say "engram uninstall reported a problem (above); removing the engine anyway"
elif command -v engram >/dev/null 2>&1; then
  ENGRAM_UNINSTALL_SCRIPT=1 engram uninstall || true
fi
if [ -L "$BIN_DIR/engram" ] || [ -f "$BIN_DIR/engram" ]; then rm -f "$BIN_DIR/engram"; say "removed $BIN_DIR/engram"; fi
for v in "$ROOT"/venv "$ROOT"/venv-*; do [ -d "$v" ] && rm -rf "$v" && say "removed $v"; done
rmdir "$ROOT" 2>/dev/null || true
# The one line install.sh wrote into a shell profile so that a terminal finds `engram`. Only that line: it is marked.
PROFILE_MARK='# engram-installer'
for f in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.zshrc" "${ZDOTDIR:-$HOME}/.zshrc"; do
  [ -f "$f" ] && grep -q "$PROFILE_MARK\$" "$f" 2>/dev/null || continue
  kept="$(sed "/$PROFILE_MARK\$/d" "$f")" || continue
  { [ -z "$kept" ] || printf '%s\n' "$kept"; } > "$f" && say "removed engram's PATH line from $f"
done
if command -v pipx >/dev/null 2>&1 && pipx list --short 2>/dev/null | grep -q '^engram-ai-memory'; then
  pipx uninstall engram-ai-memory >/dev/null 2>&1 && say "removed an engram installed with pipx"
fi
say "Engram is removed. Unless you deleted it first, your data was kept: the store (its folder is named above), ~/.engram with the keys of this machine, and your backups (~/engram-backups unless you moved them). Deleting those folders deletes it. Restart Claude Code."
