
$ErrorActionPreference = 'Continue'
$EngramPublicRepo = 'git+https://github.com/ad-astra26/engram-public.git'

function Install-Engram {
  function Say  ($m) { Write-Host "-> $m" }
  function OK   ($m) { Write-Host "   ok  $m" -ForegroundColor Green }
  function Warn ($m) { Write-Host "   !   $m" -ForegroundColor Yellow }
  function Die  ($m) { throw "ENGRAM-INSTALL: $m" }

  $Repo   = if ($env:ENGRAM_REPO_URL) { $env:ENGRAM_REPO_URL } else { $EngramPublicRepo }
  $Root   = if ($env:ENGRAM_INSTALL_DIR) { $env:ENGRAM_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\engram' }
  $BinDir = Join-Path $Root 'bin'

  # 1. Python 3.11.4+ ------------------------------------------------------------------------------
  # Windows ships an "App Execution Alias" python.exe under WindowsApps that only opens the Store. It is on
  # PATH and it is NOT Python, so a candidate is skipped by its path and then RUN, never trusted by name.
  function Find-Python {
    $cands = @()
    foreach ($n in @('python', 'python3', 'py')) {
      foreach ($c in @(Get-Command $n -All -ErrorAction SilentlyContinue)) {
        if ($c.Source -and $c.Source -notlike '*\WindowsApps\*') { $cands += $c.Source }
      }
    }
    # A per-user python.org/winget install does not always put itself on PATH.
    $cands += @(Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe') -ErrorAction SilentlyContinue |
                Sort-Object FullName -Descending | ForEach-Object { $_.FullName })
    foreach ($exe in ($cands | Select-Object -Unique)) {
      $pre = if ((Split-Path $exe -Leaf) -eq 'py.exe') { @('-3') } else { @() }
      $out = & $exe @pre -c "import sys; print(sys.executable if sys.version_info >= (3, 11, 4) else '')" 2>$null
      if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path "$out")) { return "$out".Trim() }
    }
    return $null
  }

  $py = Find-Python
  if (-not $py) {
    Warn 'Python 3.11.4 or newer was not found.'
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) { Die 'install Python 3.12 from https://www.python.org/downloads/ (not the Microsoft Store), then run this again.' }
    $ans = if ($env:ENGRAM_INSTALL_PYTHON) { $env:ENGRAM_INSTALL_PYTHON } else { Read-Host '   Install Python 3.12 now with winget? [Y/n]' }
    if ($ans -match '^(n|no)$') { Die 'Python is required. Install Python 3.12 from https://www.python.org/downloads/, then run this again.' }
    Say 'Installing Python 3.12 with winget...'
    & winget install --exact --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $py = Find-Python
    if (-not $py) { Die 'winget finished but no Python 3.11.4+ can be found. Open a new terminal and run this again.' }
  }
  OK "python: $py"

  # 2. the engine, in its own venv (no admin rights; the system Python is never touched) -------------
  # One spelling for extras on a URL: `name[extras] @ url` (`url[extras]` is rejected by pip). The name is the
  # DISTRIBUTION, engram-ai-memory, not the command.
  if ($Repo -match '://') { $Spec = "engram-ai-memory[sync,secrets] @ $Repo" } else { $Spec = "$Repo[sync,secrets]" }
  Say 'Installing the engram engine...'
  # A FRESH venv per install, beside the old one. While Claude Code is open its engram MCP server holds the old
  # venv's files, and Windows refuses to overwrite a file in use - an in-place upgrade fails with "Access is denied".
  # A new folder touches nothing in use; old ones are removed when nothing holds them any more.
  $Venv = Join-Path $Root ('venv-' + (Get-Date -Format 'yyyyMMddHHmmss'))
  & $py -m venv $Venv
  if ($LASTEXITCODE -ne 0) { Die "could not create a venv at $Venv" }
  $vpy = Join-Path $Venv 'Scripts\python.exe'
  & $vpy -m pip install --quiet --disable-pip-version-check --upgrade pip 2>$null | Out-Null
  & $vpy -m pip install --quiet --disable-pip-version-check $Spec
  if ($LASTEXITCODE -ne 0) { Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue; Die "pip could not install the engine (output above)." }
  $exe = Join-Path $Venv 'Scripts\engram.exe'
  if (-not (Test-Path $exe)) { Die 'the package installed but produced no engram.exe.' }
  New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
  $engram = Join-Path $BinDir 'engram.exe'
  # A running engram.exe cannot be overwritten but CAN be renamed: move it aside, then place the new one.
  if (Test-Path $engram) { Move-Item $engram (Join-Path $BinDir ('engram.old-' + (Get-Date -Format 'yyyyMMddHHmmss') + '.exe')) -Force }
  Copy-Item $exe $engram -Force
  Get-ChildItem $BinDir -Filter 'engram.old-*.exe' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
  Get-ChildItem $Root -Directory -Filter 'venv*' -ErrorAction SilentlyContinue | Where-Object { $_.FullName -ne $Venv } |
    ForEach-Object { Remove-Item -Recurse -Force $_.FullName -ErrorAction SilentlyContinue }

  # On PATH for every future terminal, and for this one.
  $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
  if (($userPath -split ';') -notcontains $BinDir) {
    [Environment]::SetEnvironmentVariable('Path', "$BinDir;$userPath", 'User')
    OK "added $BinDir to your user PATH"
  }
  if (($env:Path -split ';') -notcontains $BinDir) { $env:Path = "$BinDir;$env:Path" }

  # Another engram earlier on PATH would shadow this one. An older pipx install of ours is removed; anything
  # else is named, with how to remove it.
  foreach ($other in @(Get-Command engram -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -and ($_.Source -ne $engram) })) {
    $pipx = Get-Command pipx -ErrorAction SilentlyContinue
    if ($pipx -and ((& pipx list --short 2>$null) -match '^engram-ai-memory')) {
      & pipx uninstall engram-ai-memory 2>$null | Out-Null
      OK "removed an older engram installed with pipx ($($other.Source))"
    } elseif (Test-Path $other.Source) {
      Warn "an older engram is also on your PATH: $($other.Source) - delete it, or it may run instead of this one."
    }
  }

  $ver = & $engram --version 2>$null
  if ($LASTEXITCODE -ne 0) { Die "engram was installed but does not run: $engram" }
  OK "engine: $ver ($engram)"

  # 3. the store, its self-test, and the background worker ------------------------------------------
  $initOut = & $engram init 2>&1 | ForEach-Object { "$_" }
  if ($LASTEXITCODE -ne 0) { $initOut | ForEach-Object { Write-Host "   $_" }; Die "'engram init' failed (above)." }
  OK "store: $(& $engram store-path)"

  # 4. Claude Code: the MCP server (user scope, the bare name `engram`) and the plugin ---------------
  if (Get-Command claude -ErrorAction SilentlyContinue) {
    Say 'Registering with Claude Code...'
    & claude mcp remove engram -s user *> $null
    & claude mcp add engram -s user -- engram mcp *> $null
    & claude mcp get engram *> $null
    if ($LASTEXITCODE -ne 0) { Die "registered, but 'claude mcp get engram' cannot see it. Please report this." }
    OK 'mcp: engram (user scope)'
    if (-not ((& claude plugin list 2>$null) -match 'engram@engram')) {
      & claude plugin marketplace add ad-astra26/engram-public *> $null
      & claude plugin install engram@engram -s user *> $null
    }
    if ((& claude plugin list 2>$null) -match 'engram@engram') { OK 'plugin: engram@engram' }
    else { Warn 'the plugin did not install - Engram works, but sessions will not be captured. Run: claude plugin install engram@engram -s user' }
    & $engram dedupe-hooks *> $null
  } else {
    Warn 'Claude Code (the claude command) was not found. After installing it, run this installer again.'
  }

  Write-Host ''
  & $engram doctor
  Write-Host ''
  Write-Host 'Installed. Now fully quit and reopen Claude Code: its tools and hooks load when it starts.'
  Write-Host 'Check health any time with: engram doctor    Remove it with: irm https://engram.is/uninstall.ps1 | iex'
  return $true
}

$ok = $false
try { $ok = Install-Engram } catch { Write-Host "   x   $($_.Exception.Message -replace '^ENGRAM-INSTALL: ', '')" -ForegroundColor Red }
# Only a run from a FILE sets an exit code (CI). Piped into `iex`, `exit` would close the user's window.
if ($PSCommandPath) { if ($ok) { exit 0 } else { exit 1 } }
