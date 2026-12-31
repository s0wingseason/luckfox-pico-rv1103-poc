$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$UtExe = Join-Path $RepoRoot "tools\upgrade_tool.exe"
$PinnedCommit = "9765a709db7dc0732a53f1665e0c0f0074764ec7"
$ExpectedSha256 = "95DBCCAB1E0014F1783FECD5DAEFB14C628C7980A1DD0EC3D23A7FBE9047DDC8"

$SkipDownload = $false
foreach ($a in $args) {
    if ($a -in @("--verify-only", "--help", "-h")) { $SkipDownload = $true }
}

if ((-not $SkipDownload) -and (-not (Test-Path $UtExe))) {
    Write-Host "[Setup] Downloading pinned Luckfox Windows upgrade_tool.exe ($($PinnedCommit.Substring(0,8)))..."
    $ToolDir = Split-Path -Parent $UtExe
    New-Item -ItemType Directory -Force -Path $ToolDir | Out-Null
    $TmpFile = "$UtExe.tmp"
    $Url = "https://raw.githubusercontent.com/LuckfoxTECH/luckfox-pico/$PinnedCommit/tools/windows/SocToolKit/bin/windows/upgrade_tool.exe"
    Invoke-WebRequest -Uri $Url -OutFile $TmpFile -UseBasicParsing
    $ActualSha256 = (Get-FileHash -Path $TmpFile -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($ActualSha256 -ne $ExpectedSha256) {
        Remove-Item -Force $TmpFile -ErrorAction SilentlyContinue
        throw "SHA-256 verification failed for upgrade_tool.exe! Expected $ExpectedSha256, got $ActualSha256"
    }
    Move-Item -Force $TmpFile $UtExe
}

& python (Join-Path $RepoRoot "scripts\boot_poc.py") @args
exit $LASTEXITCODE
