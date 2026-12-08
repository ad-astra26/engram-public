#!/usr/bin/env bash
set -euo pipefail

REPO="${ENGRAM_REPO:-git+https://github.com/ad-astra26/engram-public.git}"

g=$'\033[32m'; y=$'\033[33m'; z=$'\033[0m'
say()  { printf '%s\n' "$*"; }
ok()   { printf '%s✓%s %s\n' "$g" "$z" "$*"; }
warn() { printf '%s⚠%s %s\n' "$y" "$z" "$*"; }
ask()  { printf '%s [y/N] ' "$1"; read -r a </dev/tty 2>/dev/null || a=n; [[ "$a" =~ ^[Yy] ]]; }

say "── Engram setup ───────────────────────────────────────"

# ── 1. Python 3.11+ (offer to install if missing) ──────────────────────────
find_python() {
  local p ver maj min
  for p in python3.13 python3.12 python3.11 python3 python; do
    command -v "$p" >/dev/null 2>&1 || continue
    # the PATCH level matters. `tarfile.extractall(filter="data")` — the path-traversal guard
    # `vault.restore` depends on — only exists from 3.11.4, so 3.11.0–.3 would install an Engram
    # whose backups cannot be restored. This is the runtime half of `requires-python`.
    ver=$("$p" -c 'import sys;print("%d %d %d"%sys.version_info[:3])' 2>/dev/null) || continue
    read -r maj min pat <<<"$ver"
    [[ "$maj" -eq 3 && ( "$min" -gt 11 || ( "$min" -eq 11 && "$pat" -ge 4 ) ) ]] && { printf '%s' "$p"; return 0; }
  done
  return 1
}

if ! PY=$(find_python); then
  warn "Python 3.11+ not found."
  if [[ "$(uname -s)" == "Darwin" ]]; then
    if command -v brew >/dev/null 2>&1 && ask "Install Python 3.12 via Homebrew now?"; then
      brew install python@3.12
    else
      warn "Install Python 3.11+ ('brew install python@3.12' or https://python.org), then re-run."; exit 1
    fi
  elif command -v apt-get >/dev/null 2>&1 && ask "Install Python via apt now (uses sudo)?"; then
    sudo apt-get update && sudo apt-get install -y python3 python3-pip python3-venv pipx
  elif command -v dnf >/dev/null 2>&1 && ask "Install Python via dnf now (uses sudo)?"; then
    sudo dnf install -y python3 python3-pip pipx
  else
    warn "Install Python 3.11+ with your package manager, then re-run."; exit 1
  fi
  PY=$(find_python) || { warn "Python still not found after install."; exit 1; }
fi
ok "using $("$PY" --version 2>&1)"

# ── 2. the engine, ON PATH — pipx isolates it AND ensures PATH (no silent 'not found') ──
say "Installing the engram engine…"
ENGRAM=""
if ! command -v pipx >/dev/null 2>&1 && ! "$PY" -m pipx --version >/dev/null 2>&1; then
  ask "Install pipx (recommended — installs 'engram' isolated and on your PATH)?" \
    && "$PY" -m pip install --user pipx >/dev/null 2>&1 || true
fi
if command -v pipx >/dev/null 2>&1 || "$PY" -m pipx --version >/dev/null 2>&1; then
  PIPX=$(command -v pipx || echo "$PY -m pipx")
  $PIPX install --force "$REPO" && $PIPX ensurepath >/dev/null 2>&1 || true
  ENGRAM="$("$PY" -m pipx environment --value PIPX_BIN_DIR 2>/dev/null || echo "$HOME/.local/bin")/engram"
else
  warn "pipx unavailable — using 'pip install --user'."
  "$PY" -m pip install --user --upgrade "$REPO"
  ENGRAM="$("$PY" -m site --user-base)/bin/engram"
fi
command -v engram >/dev/null 2>&1 && ENGRAM=engram
if ! { [[ "$ENGRAM" == "engram" ]] || [[ -x "$ENGRAM" ]]; }; then
  warn "'engram' installed but not on PATH yet. Add this dir to PATH and open a NEW terminal:"
  warn "   $(dirname "$ENGRAM")"
fi

# ── 3. store + self-test (report honestly - do not claim success if it failed) ──
say "Creating your store + self-test…"
if ! "$ENGRAM" init; then
  warn "engram init did not pass its self-test. See the output above; nothing to reload yet."
  exit 1
fi

say ""
ok "Engram is operational -- store created and self-test passed."
say "${y}IMPORTANT:${z} fully QUIT and REOPEN Claude Code now (a full restart, not just /reload-plugins)."
say "  pipx just added engram to your PATH, but Claude Code only reads PATH at startup, so the engram"
say "  MCP server can't be found until you restart. After reopening, /mcp should show engram connected."
say "  (engram is at: ${ENGRAM})"
