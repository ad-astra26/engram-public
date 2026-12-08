#!/usr/bin/env sh
set -eu

REPO="${ENGRAM_REPO_URL:-git+https://github.com/ad-astra26/engram-public.git}"
BOLD=''; DIM=''; RED=''; GRN=''; OFF=''
if [ -t 1 ]; then BOLD=$(printf '\033[1m'); DIM=$(printf '\033[2m'); RED=$(printf '\033[31m'); GRN=$(printf '\033[32m'); OFF=$(printf '\033[0m'); fi
say()  { printf '%s→%s %s\n' "$BOLD" "$OFF" "$1"; }
ok()   { printf '  %s✓%s %s\n' "$GRN" "$OFF" "$1"; }
die()  { printf '  %s✗%s %s\n' "$RED" "$OFF" "$1" >&2; exit 1; }

# ── 1 · Python ───────────────────────────────────────────────────────────────────────────────────
PY=""
for c in python3 python; do command -v "$c" >/dev/null 2>&1 && { PY="$c"; break; }; done
[ -n "$PY" ] || die "Python 3 not found. Install it (macOS: brew install python; Debian/Ubuntu: sudo apt install python3 python3-pip python3-venv) and re-run."
"$PY" -c 'import sys; raise SystemExit(0 if sys.version_info>=(3,11,4) else 1)' \
  || die "Python 3.11.4+ required (found $("$PY" -V 2>&1))."
ok "python: $(command -v "$PY") ($("$PY" -V 2>&1))"

say "Installing the engram engine…"

case "$REPO" in
  *://*) SPEC="engram-ai-memory[sync,secrets] @ $REPO" ;;
  *)     SPEC="$REPO[sync,secrets]" ;;
esac

BIN_DIR="${ENGRAM_BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"
if command -v engram >/dev/null 2>&1 && [ -z "${ENGRAM_FORCE:-}" ]; then
  ok "already installed: $(command -v engram)"
elif command -v pipx >/dev/null 2>&1; then
  # pipx is the nicest install when it is ALREADY present: isolated, and it manages PATH itself.
  pipx install --force "$SPEC" >/dev/null 2>&1 || die "pipx install failed. Retry with: pipx install '$SPEC'"
  pipx ensurepath >/dev/null 2>&1 || true
  PATH="$("$PY" -m pipx environment --value PIPX_BIN_DIR 2>/dev/null || echo "$BIN_DIR"):$PATH"; export PATH
else
  VENV="${ENGRAM_VENV:-$HOME/.local/share/engram/venv}"
  say "  no pipx — using a dedicated venv at $VENV"
  "$PY" -m venv "$VENV" >/dev/null 2>&1 || die "could not create a venv at $VENV (need python3-venv: sudo apt install python3-venv)"
  "$VENV/bin/python" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  if ! err="$("$VENV/bin/python" -m pip install --quiet "$SPEC" 2>&1)"; then
    printf '%s\n' "$err" | tail -5 >&2
    die "install into the venv failed (pip output above). Retry with: $VENV/bin/python -m pip install '$SPEC'"
  fi
  [ -x "$VENV/bin/engram" ] || die "the package installed but produced no \`engram\` console script."
  ln -sf "$VENV/bin/engram" "$BIN_DIR/engram"
  PATH="$BIN_DIR:$PATH"; export PATH
  case ":$PATH:" in
    *":$BIN_DIR:"*) : ;;
    *) printf '  %s!%s add this to your shell profile:  export PATH="%s:$PATH"\n' "$RED" "$OFF" "$BIN_DIR" ;;
  esac
fi

# ── 3 · VERIFY the engine, before claiming anything ──────────────────────────────────────────────
command -v engram >/dev/null 2>&1 \
  || die "installed, but \`engram\` is still not on PATH. Add your user bin dir (usually ~/.local/bin) to PATH and re-run."
engram --version >/dev/null 2>&1 || engram --help >/dev/null 2>&1 \
  || die "\`engram\` is on PATH but does not run."
ok "engine: $(command -v engram)"

# ── 4 · the store ────────────────────────────────────────────────────────────────────────────────
_init_out="$(engram init 2>&1)" || { printf '%s\n' "$_init_out" >&2; die "\`engram init\` failed (above). Fix that, then re-run the installer."; }
ok "store: $(engram store-path)"

if command -v claude >/dev/null 2>&1; then
  say "Registering the MCP server…"
  claude mcp remove engram -s user >/dev/null 2>&1 || true
  claude mcp add engram -s user -- engram mcp >/dev/null 2>&1 \
    || die "\`claude mcp add\` failed. Run it yourself: claude mcp add engram -s user -- engram mcp"
  claude mcp get engram >/dev/null 2>&1 \
    || die "registered, but \`claude mcp get engram\` cannot see it. Report this — it means the CLI and its own registry disagree."
  ok "mcp: engram (user scope) → tools are \`mcp__engram__engram_ask\`"
else
  printf '  %s!%s claude CLI not found — skipping MCP registration. After installing Claude Code run:\n      claude mcp add engram -s user -- engram mcp\n' "$RED" "$OFF"
fi

if command -v claude >/dev/null 2>&1; then
  if claude plugin list 2>/dev/null | grep -q "engram@engram"; then
    ok "plugin: engram@engram (session hooks + /engram command)"
  else
    say "Installing the plugin (session hooks + commands)…"
    claude plugin marketplace add ad-astra26/engram-public >/dev/null 2>&1 || true
    if claude plugin install engram@engram -s user >/dev/null 2>&1; then
      ok "plugin: engram@engram"
    else
      printf '  %s!%s plugin not installed — Engram still works, but sessions will not autosearch.\n      Install it with: claude plugin marketplace add ad-astra26/engram-public \&\& claude plugin install engram@engram -s user\n' "$RED" "$OFF"
    fi
  fi
fi

if command -v engram >/dev/null 2>&1; then
  # Report only what actually happened. The first version printed "de-duplicated" whenever the
  # command merely SUCCEEDED — including on a clean install with nothing to remove, which is a small
  # lie in the one output a user reads to decide whether to trust the install.
  _dh="$(engram dedupe-hooks 2>/dev/null || true)"
  case "$_dh" in
    *"removed"*) ok "$_dh (plugin owns hooks)" ;;
    *)           : ;;
  esac
fi

printf '\n'
engram doctor || true
printf '\n%sInstalled.%s %sNow FULLY RESTART Claude Code%s — tools and hooks are registered at session start,\nso a running session will not see them.\n' "$BOLD" "$OFF" "$BOLD" "$OFF"
printf '%sVerify any time with:%s engram doctor\n' "$DIM" "$OFF"
