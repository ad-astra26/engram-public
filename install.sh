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

# ── 2 · the engine, ON PATH ──────────────────────────────────────────────────────────────────────
# The engine gets a venv of its own and a link on PATH. The PATH is the whole point: the session hooks
# spawn the BARE command `engram` by name (they must — a path without an extension cannot execute on
# Windows, so exec-form + PATH is the only cross-platform shape).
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
# A release is downloaded with git. Asked for HERE, before anything is made: without it the install step fails deep
# inside pip, after a folder was created and removed again.
case "$REPO" in
  git+*) command -v git >/dev/null 2>&1 || die "git was not found, and engram is downloaded with it. Install git (Debian/Ubuntu: sudo apt install git; macOS: xcode-select --install), then run the installer again." ;;
esac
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
  die "the install step failed (pip's own lines are above); nothing was changed. Fix what they name, then run the installer again."
fi
[ -x "$VENV/bin/engram" ] || die "the package installed but produced no \`engram\` console script."
if "$VENV/bin/engram" extras --help >/dev/null 2>&1; then
  "$VENV/bin/engram" extras restore || printf '  %s!%s an optional part could not be added to this version (above); engram itself is installed.\n' "$RED" "$OFF"
fi
# ── the upgrade cannot half-happen ── on a machine with a store, the NEW engine takes a verified
# backup and migrates the store BEFORE it becomes current. Any failure: the new venv is deleted and the old engine
# and the store stay exactly as they were.
_store="$("$VENV/bin/engram" store-path 2>/dev/null || true)"
if [ -n "$_store" ] && [ -d "$_store" ]; then
  if "$VENV/bin/engram" migrate --help >/dev/null 2>&1; then
    "$VENV/bin/engram" migrate --pre-upgrade || { rm -rf "$VENV"; die "the store could not be backed up or migrated (above) — nothing was changed; your engram is as it was."; }
  else
    # An engram from before stores had a format version has no `migrate` and no format check:
    # install it only over a format-1 store.
    _fmt="$(cat "$_store/FORMAT" 2>/dev/null || echo 1)"
    [ "$_fmt" = "1" ] || { rm -rf "$VENV"; die "this engram is older than your store's format ($_fmt) — it would misread it. Nothing was changed. Restore the pre-upgrade backup first to go back."; }
  fi
fi
ln -sfn "$VENV/bin/engram" "$BIN_DIR/engram"
for old in "$ROOT"/venv "$ROOT"/venv-*; do [ -d "$old" ] && [ "$old" != "$VENV" ] && rm -rf "$old"; done
# Remembered BEFORE this script adds the folder for its own steps: what must be told is whether the PERSON's next
# command finds `engram`, and that is the PATH the installer was started with. Tested after the line below, the folder
# is always there, and the warning could never print (a walk from the public documents ended at `command not found`).
PATH_AT_START="$PATH"
PATH="$BIN_DIR:$PATH"; export PATH

# An older engram that would run instead of this one: one installed with pipx is removed; anything else is named.
if command -v pipx >/dev/null 2>&1 && pipx list --short 2>/dev/null | grep -q '^engram-ai-memory'; then
  pipx uninstall engram-ai-memory >/dev/null 2>&1 && ok "removed an older engram installed with pipx"
fi
hash -r 2>/dev/null || true
[ "$(command -v engram)" = "$BIN_DIR/engram" ] \
  || printf '  %s!%s another engram comes first on your PATH: %s — remove it, or it runs instead of this one.\n' "$RED" "$OFF" "$(command -v engram)"
ON_PATH=no
case ":$PATH_AT_START:" in
  *":$BIN_DIR:"*) ON_PATH=yes ;;
esac

# ── the command on the PATH of the person's NEXT terminal ────────────────────────────────────
PROFILE_MARK='# engram-installer'
PROFILE_SAID=''
PROFILE_NEW=no                                     # did this run WRITE the line anywhere? A second install does not.
write_profile() {
  [ "$ON_PATH" = no ] || return 0                  # the folder is found already: there is nothing to add
  [ -z "${ENGRAM_NO_PROFILE:-}" ] || return 0      # the person keeps their own profile, and is told the line instead
  case "$(basename "${SHELL:-sh}")" in
    zsh)  mine="${ZDOTDIR:-$HOME}/.zshrc" ;;
    bash) mine="$HOME/.bashrc" ;;
    *)    mine="$HOME/.profile" ;;
  esac
  [ -f "$mine" ] || : > "$mine" 2>/dev/null || true
  line="case \":\$PATH:\" in *\":$BIN_DIR:\"*) ;; *) export PATH=\"$BIN_DIR:\$PATH\" ;; esac  $PROFILE_MARK"
  for f in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.zshrc" "$mine"; do
    [ -f "$f" ] || continue
    case ", $PROFILE_SAID, " in *", $f, "*) continue ;; esac    # `$mine` is usually one of the four: once is enough
    if [ "$(grep -c "$PROFILE_MARK\$" "$f" 2>/dev/null)" != 1 ] || ! grep -qxF -- "$line" "$f" 2>/dev/null; then
      kept="$(sed "/$PROFILE_MARK\$/d" "$f" 2>/dev/null)" || continue
      { [ -z "$kept" ] || printf '%s\n' "$kept"; printf '%s\n' "$line"; } > "$f" 2>/dev/null || continue
      PROFILE_NEW=yes
    fi
    PROFILE_SAID="$PROFILE_SAID${PROFILE_SAID:+, }$f"
  done
}
write_profile

path_note() {
  # Says the same thing twice on purpose: here, and again under "Installed.", where the next step is read.
  [ "$ON_PATH" = no ] || return 0
  if [ -n "$PROFILE_SAID" ]; then
    did="the PATH line for $BIN_DIR is already in $PROFILE_SAID"        # an earlier install wrote it: nothing was added
    [ "$PROFILE_NEW" = no ] || did="added $BIN_DIR to your PATH in $PROFILE_SAID"
    printf '  %s✓%s %s\n      A new terminal (and Claude Code started from one) finds `engram`. In this terminal, run:\n      export PATH="%s:$PATH"\n' "$GRN" "$OFF" "$did" "$BIN_DIR"
  else
    printf '  %s!%s `engram` is in %s, which is not on your PATH: a terminal (and Claude Code) will not find it.\n      Run this here, and add it to your shell profile (~/.profile, ~/.bashrc or ~/.zshrc):\n      export PATH="%s:$PATH"\n' "$RED" "$OFF" "$BIN_DIR" "$BIN_DIR"
  fi
}
path_note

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

# ── 5 · the MCP server — user scope, so it is `engram` in EVERY project ─────────────────────────
if command -v claude >/dev/null 2>&1; then
  say "Registering the MCP server…"
  claude mcp remove engram -s user >/dev/null 2>&1 || true
  claude mcp add engram -s user -- engram mcp >/dev/null 2>&1 \
    || die "\`claude mcp add\` failed. Run it yourself: claude mcp add engram -s user -- engram mcp"
  claude mcp get engram >/dev/null 2>&1 \
    || die "registered, but \`claude mcp get engram\` cannot see it. Report this — it means the CLI and its own registry disagree."
  ok "mcp: engram (user scope) → tools are \`mcp__engram__engram_ask\`"
else
  # ONE procedure, the same as on Windows: the installer connects both halves (the tools here, the session hooks
  # below), so the advice is to run it again, never one of the two commands.
  printf '  %s!%s Claude Code (the `claude` command) was not found: engram is not connected to it yet.\n      After installing Claude Code, run this installer again.\n' "$RED" "$OFF"
fi

# ── 6 · the plugin (hooks + slash commands) ──────────────────────────────────────────────────────
# The two halves compose deliberately: THIS script owns the engine, PATH and the MCP registration;
# the PLUGIN owns hooks and commands. They are separate because a plugin cannot install an engine (no
# post-install hook) and this script should not write hooks into the settings.json that Claude Code manages.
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

# ── 6b · ONE hook layer ──────────────────────────────────────────────────────────────────────────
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

# ── 7 · what is installed, read back ─────────────────────────────────────────────────────────────
printf '\n'
engram doctor || true
# "Installed." is said only when it is connected: over a report that reads "broken: hooks" it told the person to
# reopen a program that had nothing of engram's in it.
if command -v claude >/dev/null 2>&1; then
  printf '\n%sInstalled.%s Next: fully quit and reopen Claude Code, then open any project and work as usual -\nengram captures each session and offers what it learned when it applies.\n' "$BOLD" "$OFF"
else
  printf '\n%sThe engine is installed, and NOT connected to Claude Code%s (its `claude` command was not found):\nno engram tools and no session hooks are registered, which is what the report above calls broken.\nInstall Claude Code, then run this installer again: it connects both.\n' "$BOLD" "$OFF"
fi
printf '%sGetting started:%s https://engram.is/docs/getting-started.html\n' "$BOLD" "$OFF"
printf '%sCheck health:%s engram doctor    %sUpdate:%s engram update    %sRemove:%s curl -fsSL https://engram.is/uninstall.sh | sh\n' "$DIM" "$OFF" "$DIM" "$OFF" "$DIM" "$OFF"
path_note
