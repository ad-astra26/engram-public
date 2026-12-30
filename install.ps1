
$ErrorActionPreference = 'Continue'
$EngramPublicRepo = 'git+https://github.com/ad-astra26/engram-public.git'

function Install-Engram {
  # INSIDE A FUNCTION, everything a program prints is the function's RETURN VALUE unless it is sent to the host: init's
  # question and doctor's report were collected into `$ok` and never shown. Every program whose output a
  # person must see is piped to Out-Host; Python is unbuffered so its lines appear as they happen.
  $env:PYTHONUNBUFFERED = '1'
  # engram prints UTF-8; through Out-Host PowerShell decodes it with the console's code page (OEM 852 on a Czech
  # Windows), which garbled every dash and mark. UTF-8 for the length of the install; the user's setting comes back.
  $script:EngramPrevEncoding = [Console]::OutputEncoding
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  function Say  ($m) { Write-Host "-> $m" }
  function OK   ($m) { Write-Host "   ok  $m" -ForegroundColor Green }
  function Warn ($m) { Write-Host "   !   $m" -ForegroundColor Yellow }
  function Die  ($m) { throw "ENGRAM-INSTALL: $m" }

  # Which RELEASE: a tagged release, never the default branch. ENGRAM_VERSION=vX.Y.Z pins one (and is how you roll
  # back); otherwise the latest. If it cannot be resolved, stop. ENGRAM_REPO_URL is for CI and development only.
  if ($env:ENGRAM_REPO_URL) { $Repo = $env:ENGRAM_REPO_URL } else {
    $Version = $env:ENGRAM_VERSION
    if (-not $Version) {
      try { $Version = (Invoke-RestMethod -UseBasicParsing 'https://api.github.com/repos/ad-astra26/engram-public/releases/latest').tag_name } catch { $Version = $null }
    }
    if (-not $Version) { Die 'could not find the latest engram release (no network, or GitHub unreachable). Retry, or pin one: $env:ENGRAM_VERSION = "v0.2.0"' }
    $Repo = "$EngramPublicRepo@$Version"
    OK "release: $Version"
  }
  # A release is downloaded with git. Asked for here, before anything is made.
  if ($Repo -like 'git+*' -and -not (Get-Command git -ErrorAction SilentlyContinue)) {
    Die 'git was not found, and engram is downloaded with it. Install git (winget install --id Git.Git -e), open a new terminal, then run the installer again.'
  }
  $Root   = if ($env:ENGRAM_INSTALL_DIR) { $env:ENGRAM_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\engram' }
  $BinDir = Join-Path $Root 'bin'

  # -- 1. Python 3.11.4+ ------------------------------------------------------------------------------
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

  # -- 2. the engine, in its own venv (no admin rights; the system Python is never touched) -------------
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
  & $vpy -m pip install --quiet --disable-pip-version-check $Spec | Out-Host
  if ($LASTEXITCODE -ne 0) { Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue; Die "pip could not install the engine (output above)." }
  $exe = Join-Path $Venv 'Scripts\engram.exe'
  if (-not (Test-Path $exe)) { Die 'the package installed but produced no engram.exe.' }
  # the optional parts this machine chose (`engram extras add`) go into the NEW folder too, or an update
  # would drop them. Asked of the new engine; a release older than the command has none. Before the store is touched:
  # one of them is built from source and takes minutes. A part that cannot be added back is said and stops nothing.
  & $exe extras --help *> $null
  if ($LASTEXITCODE -eq 0) {
    & $exe extras restore | Out-Host
    if ($LASTEXITCODE -ne 0) { Warn 'an optional part could not be added to this version (above); engram itself is installed.' }
  }
  # The upgrade cannot half-happen: on a machine with a store, the NEW engine takes a verified backup and migrates the
  # store BEFORE it becomes current. Any failure: the new venv is deleted; the old engine and the store are untouched.
  $store = (& $exe store-path 2>$null | Select-Object -First 1)
  if ($store -and (Test-Path $store)) {
    & $exe migrate --help *> $null
    if ($LASTEXITCODE -eq 0) {
      & $exe migrate --pre-upgrade | Out-Host
      if ($LASTEXITCODE -ne 0) { Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue; Die 'the store could not be backed up or migrated (above) - nothing was changed; your engram is as it was.' }
    } else {
      # An engram from before the store format existed has no `migrate`: install it only over a format-1 store.
      $fmtFile = Join-Path $store 'FORMAT'
      $fmt = if (Test-Path $fmtFile) { (Get-Content $fmtFile -Raw).Trim() } else { '1' }
      if ($fmt -ne '1') { Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue; Die "this engram is older than your store's format ($fmt) - it would misread it. Nothing was changed." }
    }
  }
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

  # -- 3. the store, its self-test, and the background worker ------------------------------------------
  # LIVE, never captured: `init` asks one question when a person is at the console (how to tell projects apart), and a
  # captured prompt is invisible: the install looks hung. CI has no console to ask.
  $env:ENGRAM_INSTALLER = '1'      # init then leaves the Claude Code steps to us, instead of listing them as to-do
  & $engram init | Out-Host
  if ($LASTEXITCODE -ne 0) { Die "'engram init' failed (above)." }
  OK "store: $(& $engram store-path)"

  # -- 4. Claude Code: the MCP server (user scope, the bare name `engram`) and the plugin ---------------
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

  # -- 5. what is installed, read back -----------------------------------------------------------------
  Write-Host ''
  & $engram doctor | Out-Host
  $global:LASTEXITCODE = 0   # doctor's red rows are not an install failure (no Claude Code yet, say); failures throw above
  Write-Host ''
  # "Installed." is said only when it is connected (the same rule as install.sh).
  if (Get-Command claude -ErrorAction SilentlyContinue) {
    Write-Host 'Installed. Next: fully quit and reopen Claude Code, then open any project and work as usual -'
    Write-Host 'engram captures each session and offers what it learned when it applies.'
  } else {
    Write-Host 'The engine is installed, and NOT connected to Claude Code (its claude command was not found):'
    Write-Host 'no engram tools and no session hooks are registered, which is what the report above calls broken.'
    Write-Host 'Install Claude Code, then run this installer again: it connects both.'
  }
  Write-Host 'Getting started: https://engram.is/docs/getting-started.html'
  Write-Host 'Check health any time with: engram doctor    Update: engram update    Remove: irm https://engram.is/uninstall.ps1 | iex'
  return $true
}

$ok = $false
try { $ok = Install-Engram } catch { Write-Host "   x   $($_.Exception.Message -replace '^ENGRAM-INSTALL: ', '')" -ForegroundColor Red } finally { if ($script:EngramPrevEncoding) { [Console]::OutputEncoding = $script:EngramPrevEncoding } }
# Only a run from a FILE sets an exit code (CI). Piped into `iex`, `exit` would close the user's window.
if ($PSCommandPath) { if ($ok) { exit 0 } else { exit 1 } }
