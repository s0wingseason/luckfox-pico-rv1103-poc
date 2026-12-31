$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$UtExe = Join-Path $RepoRoot "tools\upgrade_tool.exe"

if (-not (Test-Path $UtExe)) {
    Write-Host "[Setup] Downloading official Luckfox Windows upgrade_tool.exe..."
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $UtExe) | Out-Null
    Invoke-WebRequest -Uri "https://raw.githubusercontent.com/LuckfoxTECH/luckfox-pico/main/tools/windows/SocToolKit/bin/windows/upgrade_tool.exe" -OutFile $UtExe -UseBasicParsing
}

python (Join-Path $RepoRoot "scripts\boot_poc.py") @args
