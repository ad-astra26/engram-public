$ErrorActionPreference = 'Continue'
function Uninstall-Engram {
  $Root   = if ($env:ENGRAM_INSTALL_DIR) { $env:ENGRAM_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\engram' }
  $BinDir = Join-Path $Root 'bin'
  $engram = Join-Path $BinDir 'engram.exe'
  if (Test-Path $engram) { & $engram uninstall }
  elseif (Get-Command engram -ErrorAction SilentlyContinue) { & engram uninstall }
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
  Write-Host 'Engram is removed. Your store and ~/.engram were kept. Restart Claude Code.'
}
Uninstall-Engram
