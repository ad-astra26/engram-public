$ErrorActionPreference = "Stop"
$Repo = if ($env:ENGRAM_REPO) { $env:ENGRAM_REPO } else { "git+https://github.com/ad-astra26/engram-public.git" }

function Get-PyVersion($exe) {
  # Real Python prints "MAJ MIN". The Microsoft Store alias errors to stderr and exits non-zero, so we
  # ONLY accept output that looks like a version -- the stub is never mistaken for real Python, and its
  # error never halts us (try/catch + a lowered ErrorActionPreference around the probe).
  $out = $null
  try { $out = & $exe -c "import sys;print('%d %d'%sys.version_info[:2])" 2>$null } catch { return $null }
  if ($LASTEXITCODE -eq 0 -and $out -match '^\s*\d+\s+\d+\s*$') { return $out.Trim() }
  return $null
}

function Find-Python {
  foreach ($p in @("python3.13","python3.12","python3.11","py","python")) {
    $cmd = Get-Command $p -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    # Skip the Microsoft Store "python" ALIAS stub (it lives under WindowsApps) WITHOUT running it --
    # running it prints "Python was not found" and, under -EA Stop, would halt the whole script.
    if ($cmd.Source -and $cmd.Source -like "*WindowsApps*") { continue }
    $v = Get-PyVersion $p
    if ($v) { $maj,$min = ($v -split '\s+'); if ([int]$maj -eq 3 -and [int]$min -ge 11) { return $p } }
  }
  return $null
}

Write-Host "=== Engram setup ==="

# 1. Python 3.11+ (winget avoids the Store-alias trap; the probe is crash-proof around that stub)
$prevEAP = $ErrorActionPreference; $ErrorActionPreference = "SilentlyContinue"
$py = Find-Python
$ErrorActionPreference = $prevEAP
if (-not $py) {
  Write-Host "! Python 3.11+ not found."
  $ans = Read-Host "Install Python 3.12 via winget now? [y/N]"
  if ($ans -match '^[Yy]') {
    winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
    Write-Host "Python installed. CLOSE and re-open this terminal, then re-run setup.ps1 (PATH was updated)."
    Write-Host "If 'python' still opens the Store, turn OFF its alias: Settings > Apps > Advanced app settings > App execution aliases."
    exit 0
  } else { Write-Host "Install Python 3.11+ from https://python.org (not the Store), then re-run."; exit 1 }
}
Write-Host "OK using $(& $py --version)"

# 2. the engine, on PATH (pipx isolates it and ensures PATH)
Write-Host "Installing the engram engine..."
& $py -m pip install --user --upgrade pipx | Out-Null
& $py -m pipx install --force $Repo
& $py -m pipx ensurepath | Out-Null
$binDir = (& $py -m pipx environment --value PIPX_BIN_DIR).Trim()
$engram = Join-Path $binDir "engram.exe"
if (-not (Test-Path $engram)) { $engram = "engram" }

# 3. store + self-test (report honestly - do NOT claim success if init failed)
Write-Host "Creating your store + self-test..."
& $engram init
if ($LASTEXITCODE -ne 0) {
  Write-Host ""
  Write-Host "! engram init did not pass its self-test (exit $LASTEXITCODE). See the output above; nothing to reload yet."
  exit 1
}

Write-Host ""
Write-Host "OK Engram is operational -- store created and self-test passed."
Write-Host "IMPORTANT: fully QUIT and REOPEN Claude Code now (a full restart, not just /reload-plugins)."
Write-Host "  pipx just added engram to your PATH, but Claude Code only reads PATH when it starts, so the"
Write-Host "  engram MCP server can't be found until you restart. After reopening, /mcp should show engram connected."
Write-Host "  (engram.exe is at: $engram)"
