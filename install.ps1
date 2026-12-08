$ErrorActionPreference = 'Stop'

function Say  ($m) { Write-Host "→ $m" -ForegroundColor White }
function OK   ($m) { Write-Host "  ✓ $m" -ForegroundColor Green }
function Warn ($m) { Write-Host "  ! $m" -ForegroundColor Yellow }
function Die  ($m) { Write-Host "  ✗ $m" -ForegroundColor Red; exit 1 }

$Repo   = if ($env:ENGRAM_REPO_URL) { $env:ENGRAM_REPO_URL } else { 'git+https://github.com/ad-astra26/engram-public.git' }
$BinDir = if ($env:ENGRAM_BIN_DIR)  { $env:ENGRAM_BIN_DIR }  else { Join-Path $env:LOCALAPPDATA 'Programs\engram\bin' }

# ── 1 · Python ───────────────────────────────────────────────────────────────────────────────────
$py = $null
foreach ($c in @('python','python3','py')) {
  $cmd = Get-Command $c -ErrorAction SilentlyContinue
  if ($cmd) {
    # ⚠️ Windows ships an "App Execution Alias" stub at WindowsApps\python.exe that only opens the
    # Store. It IS on PATH and it is NOT python, so `Get-Command` alone is not evidence — run it.
    try { & $cmd.Source -c "import sys; sys.exit(0 if sys.version_info>=(3,11,4) else 1)" 2>$null } catch { continue }
    if ($LASTEXITCODE -eq 0) { $py = $cmd.Source; break }
  }
}
if (-not $py) { Die "Python 3.11.4+ not found. Install it (winget install Python.Python.3.12) and re-run." }
OK "python: $py"

# ── 2 · the engine, ON PATH ──────────────────────────────────────────────────────────────────────
Say 'Installing the engram engine…'

if ($Repo -match '://') { $Spec = "engram-ai-memory[sync,secrets] @ $Repo" } else { $Spec = "$Repo[sync,secrets]" }

$existing = Get-Command engram -ErrorAction SilentlyContinue
if ($existing -and -not $env:ENGRAM_FORCE) {
  OK "already installed: $($existing.Source)"
} elseif (Get-Command pipx -ErrorAction SilentlyContinue) {
  pipx install --force $Spec | Out-Null
  pipx ensurepath | Out-Null
} else {
  # A dedicated venv: no admin rights, no package manager, and it cannot damage the system Python.
  $venv = if ($env:ENGRAM_VENV) { $env:ENGRAM_VENV } else { Join-Path $env:LOCALAPPDATA 'Programs\engram\venv' }
  Say "  no pipx — using a dedicated venv at $venv"
  & $py -m venv $venv
  & (Join-Path $venv 'Scripts\python.exe') -m pip install --quiet --upgrade pip 2>$null
  & (Join-Path $venv 'Scripts\python.exe') -m pip install --quiet $Spec
  $exe = Join-Path $venv 'Scripts\engram.exe'
  if (-not (Test-Path $exe)) { Die "the package installed but produced no engram.exe console script." }
  New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
  Copy-Item $exe (Join-Path $BinDir 'engram.exe') -Force
  # Persist for future sessions AND fix THIS one — otherwise the verify below fails on a good install.
  $userPath = [Environment]::GetEnvironmentVariable('Path','User')
  if ($userPath -notlike "*$BinDir*") {
    [Environment]::SetEnvironmentVariable('Path', "$BinDir;$userPath", 'User')
    OK "added $BinDir to your user PATH"
  }
  $env:Path = "$BinDir;$env:Path"
}

# ── 3 · VERIFY, before claiming anything ────────────────────────────────────────────────────────
if (-not (Get-Command engram -ErrorAction SilentlyContinue)) {
  Die "installed, but 'engram' is still not on PATH. Open a NEW terminal and re-run, or add $BinDir to PATH."
}
engram --help *> $null
if ($LASTEXITCODE -ne 0) { Die "'engram' is on PATH but does not run." }
OK "engine: $((Get-Command engram).Source)"

$initOut = engram init 2>&1
if ($LASTEXITCODE -ne 0) { $initOut | Write-Host; Die "'engram init' failed (above). Fix that, then re-run the installer." }
OK "store: $(engram store-path)"

# ── 4 · the MCP server — user scope, so it is `engram` in EVERY project ─────────────────────────
if (Get-Command claude -ErrorAction SilentlyContinue) {
  Say 'Registering the MCP server…'
  claude mcp remove engram -s user *> $null
  claude mcp add engram -s user -- engram mcp *> $null
  claude mcp get engram *> $null
  if ($LASTEXITCODE -ne 0) { Die "registered, but 'claude mcp get engram' cannot see it — the CLI and its own registry disagree. Please report this." }
  OK 'mcp: engram (user scope) → tools are `mcp__engram__engram_ask`'

  # ── 5 · the plugin (hooks + commands), then ONE hook layer ──────────────────────────────────
  if (-not (claude plugin list 2>$null | Select-String -Quiet 'engram@engram')) {
    claude plugin marketplace add ad-astra26/engram-public *> $null
    claude plugin install engram@engram -s user *> $null
  }
  if (claude plugin list 2>$null | Select-String -Quiet 'engram@engram') { OK 'plugin: engram@engram' }
  else { Warn 'plugin not installed — Engram works, but sessions will not autosearch.' }
  engram dedupe-hooks *> $null   # both layers would fire, and the advisor would run twice
} else {
  Warn 'claude CLI not found — after installing Claude Code run: claude mcp add engram -s user -- engram mcp'
}

Write-Host ''
engram doctor
Write-Host ''
Write-Host 'Installed. Now FULLY RESTART Claude Code' -ForegroundColor White -NoNewline
Write-Host ' — tools and hooks are registered at session start.'
Write-Host 'Verify any time with: engram doctor' -ForegroundColor DarkGray
# Installed. `engram doctor` above reports health; its own exit code is not the installer's (a missing
# Claude Code makes a row red without the install having failed). Failures exit 1 earlier, through Die.
exit 0
