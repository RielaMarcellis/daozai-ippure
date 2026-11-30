$ErrorActionPreference = "Stop"

$ProbeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path (Split-Path -Parent $ProbeDir) "dist"
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

Push-Location $ProbeDir
try {
    cargo test
    cargo build --release
    $SrcExe = Join-Path $ProbeDir "target\release\ippure-lighthouse-probe.exe"
    $DstExe = Join-Path $DistDir "ippure-lighthouse-probe.exe"
    Copy-Item -Force $SrcExe $DstExe
    $Hash = (Get-FileHash -Algorithm SHA256 $DstExe).Hash.ToLower()
    $Size = (Get-Item $DstExe).Length
    Write-Host "Built: $DstExe ($Size bytes, SHA256: $Hash)"
} finally {
    Pop-Location
}
