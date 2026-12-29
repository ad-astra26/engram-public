$ErrorActionPreference = 'Continue'
function Uninstall-Engram {
  $Root   = if ($env:ENGRAM_INSTALL_DIR) { $env:ENGRAM_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\engram' }
  $BinDir = Join-Path $Root 'bin'
  $engram = Join-Path $BinDir 'engram.exe'
  $env:ENGRAM_UNINSTALL_SCRIPT = '1'
  if (Test-Path $engram) { & $engram uninstall }
  elseif (Get-Command engram -ErrorAction SilentlyContinue) { & engram uninstall }
  Remove-Item Env:ENGRAM_UNINSTALL_SCRIPT -ErrorAction SilentlyContinue
  $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
  $kept = ($userPath -split ';') | Where-Object { $_ -and ($_ -ne $BinDir) }
  [Environment]::SetEnvironmentVariable('Path', ($kept -join ';'), 'User')
  if (Test-Path $Root) {
    Remove-Item -Recurse -Force $Root -ErrorAction SilentlyContinue
    if (Test-Path $Root) { Write-Host "   !   some files in $Root are in use - close Claude Code and run this again." -ForegroundColor Yellow }
    else { Write-Host "-> removed $Root" }
  }
  if ((Get-Command pipx -ErrorAction SilentlyContinue) -and ((& pipx list --short 2>$null) -match '^engram-ai-memory')) {
    & pipx uninstall engram-ai-memory 2>$null | Out-Null
    Write-Host '-> removed an engram installed with pipx'
  }
  Write-Host 'Engram is removed. Unless you deleted it first, your data was kept: the store (its folder is named above), ~/.engram with the keys of this machine, and your backups (~/engram-backups unless you moved them). Deleting those folders deletes it. Restart Claude Code.'
}
Uninstall-Engram
