#!/usr/bin/env sh
set -eu

PUBLIC="https://github.com/ad-astra26/engram-public"
BOLD=''; DIM=''; RED=''; GRN=''; OFF=''
if [ -t 1 ]; then BOLD=$(printf '\033[1m'); DIM=$(printf '\033[2m'); RED=$(printf '\033[31m'); GRN=$(printf '\033[32m'); OFF=$(printf '\033[0m'); fi
say()  { printf '%s→%s %s\n' "$BOLD" "$OFF" "$1"; }
ok()   { printf '  %s✓%s %s\n' "$GRN" "$OFF" "$1"; }
die()  { printf '  %s✗%s %s\n' "$RED" "$OFF" "$1" >&2; exit 1; }

# ── 1 · Python ───────────────────────────────────────────────────────────────────────────────────
find_python() {
  for c in python3.13 python3.12 python3.11 python3 python; do
    command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; raise SystemExit(0 if sys.version_info>=(3,11,4) else 1)' 2>/dev/null \
      && { command -v "$c"; return 0; }
  done
  return 1
}
PY="$(find_python || true)"
if [ -z "$PY" ] && [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
  # Asked, never silent. Piped into `sh`, stdin is the script, so the answer is read from the terminal.
  printf '  Python 3.11.4+ was not found. Install Python 3.12 with Homebrew now? [Y/n] '
  ans="${ENGRAM_INSTALL_PYTHON:-}"; [ -n "$ans" ] || read -r ans </dev/tty || ans=n
  case "$ans" in [Nn]*) : ;; *) brew install python@3.12 && PY="$(find_python || true)" ;; esac
fi
[ -n "$PY" ] || die "Python 3.11.4+ not found. Install it (macOS: brew install python@3.12; Debian/Ubuntu: sudo apt install python3 python3-venv) and re-run."
ok "python: $(command -v "$PY") ($("$PY" -V 2>&1))"

say "Installing the engram engine…"

if [ -n "${ENGRAM_REPO_URL:-}" ]; then
  REPO="$ENGRAM_REPO_URL"
else
  VERSION="${ENGRAM_VERSION:-}"
  if [ -z "$VERSION" ]; then
    VERSION="$(curl -fsSL https://api.github.com/repos/ad-astra26/engram-public/releases/latest 2>/dev/null \
               | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -1)"
  fi
  [ -n "$VERSION" ] || die "could not find the latest engram release (no network, or GitHub unreachable). Retry, or pin one: ENGRAM_VERSION=v0.2.0"
  REPO="git+$PUBLIC.git@$VERSION"
  ok "release: $VERSION"
fi
case "$REPO" in
  *://*) SPEC="engram-ai-memory[sync,secrets] @ $REPO" ;;
  *)     SPEC="$REPO[sync,secrets]" ;;
esac

BIN_DIR="${ENGRAM_BIN_DIR:-$HOME/.local/bin}"
ROOT="${ENGRAM_INSTALL_DIR:-$HOME/.local/share/engram}"
mkdir -p "$BIN_DIR" "$ROOT"
VENV="$ROOT/venv-$(date +%Y%m%d%H%M%S)"
"$PY" -m venv "$VENV" >/dev/null 2>&1 || die "could not create a venv at $VENV (Debian/Ubuntu: sudo apt install python3-venv)"
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip >/dev/null 2>&1 || true
# ⚠️ pip's OUTPUT IS SHOWN ON FAILURE: a hidden cause costs everyone who hits it the same diagnosis.
if ! err="$("$VENV/bin/python" -m pip install --quiet --disable-pip-version-check "$SPEC" 2>&1)"; then
  printf '%s\n' "$err" | tail -5 >&2
  rm -rf "$VENV"
  die "install into the venv failed (pip output above). Retry with: $VENV/bin/python -m pip install '$SPEC'"
fi
[ -x "$VENV/bin/engram" ] || die "the package installed but produced no \`engram\` console script."
# ── the upgrade cannot half-happen ── on a machine with a store, the NEW engine takes a verified
# backup and migrates the store BEFORE it becomes current. Any failure: the new venv is deleted and the old engine
# and the store stay exactly as they were.
_store="$("$VENV/bin/engram" store-path 2>/dev/null || true)"
if [ -n "$_store" ] && [ -d "$_store" ]; then
  if "$VENV/bin/engram" migrate --help >/dev/null 2>&1; then
    "$VENV/bin/engram" migrate --pre-upgrade || { rm -rf "$VENV"; die "the store could not be backed up or migrated (above) — nothing was changed; your engram is as it was."; }
  else
    # An engram from before has no `migrate` and no format check: install it only over a format-1 store.
    _fmt="$(cat "$_store/FORMAT" 2>/dev/null || echo 1)"
    [ "$_fmt" = "1" ] || { rm -rf "$VENV"; die "this engram is older than your store's format ($_fmt) — it would misread it. Nothing was changed. Restore the pre-upgrade backup first to go back."; }
  fi
fi
ln -sfn "$VENV/bin/engram" "$BIN_DIR/engram"
for old in "$ROOT"/venv "$ROOT"/venv-*; do [ -d "$old" ] && [ "$old" != "$VENV" ] && rm -rf "$old"; done
PATH="$BIN_DIR:$PATH"; export PATH

# An older engram that would run instead of this one: one installed with pipx is removed; anything else is named.
if command -v pipx >/dev/null 2>&1 && pipx list --short 2>/dev/null | grep -q '^engram-ai-memory'; then
  pipx uninstall engram-ai-memory >/dev/null 2>&1 && ok "removed an older engram installed with pipx"
fi
hash -r 2>/dev/null || true
[ "$(command -v engram)" = "$BIN_DIR/engram" ] \
  || printf '  %s!%s another engram comes first on your PATH: %s — remove it, or it runs instead of this one.\n' "$RED" "$OFF" "$(command -v engram)"
case ":$(printenv PATH):" in
  *":$BIN_DIR:"*) : ;;
  *) printf '  %s!%s add this to your shell profile:  export PATH="%s:$PATH"\n' "$RED" "$OFF" "$BIN_DIR" ;;
esac

# ── 3 · VERIFY the engine, before claiming anything ──────────────────────────────────────────────
command -v engram >/dev/null 2>&1 \
  || die "installed, but \`engram\` is still not on PATH. Add your user bin dir (usually ~/.local/bin) to PATH and re-run."
_ver="$("$BIN_DIR/engram" --version 2>/dev/null)" || die "\`engram\` was installed but does not run: $BIN_DIR/engram"
ok "engine: $_ver ($BIN_DIR/engram)"

# ── 4 · the store ────────────────────────────────────────────────────────────────────────────────
# LIVE, never captured: `init` asks one question when a person is at the terminal, and a captured prompt is invisible —
# the install looks hung. Piped into `sh`, stdin is this script, so the answer comes from the terminal when there is one.
ENGRAM_INSTALLER=1; export ENGRAM_INSTALLER   # init leaves the Claude Code steps to us, instead of listing them as to-do
if [ -t 1 ] && (: </dev/tty) 2>/dev/null; then
  engram init </dev/tty || die "\`engram init\` failed (above). Fix that, then re-run the installer."
else
  engram init </dev/null || die "\`engram init\` failed (above). Fix that, then re-run the installer."
fi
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
printf '\n%sInstalled.%s Next: fully quit and reopen Claude Code, then open any project and work as usual -\nengram captures each session and offers what it learned when it applies.\n' "$BOLD" "$OFF"
printf '%sGetting started:%s https://engram.is/docs/getting-started.html\n' "$BOLD" "$OFF"
printf '%sCheck health:%s engram doctor    %sUpdate:%s engram update    %sRemove:%s curl -fsSL https://engram.is/uninstall.sh | sh\n' "$DIM" "$OFF" "$DIM" "$OFF" "$DIM" "$OFF"
