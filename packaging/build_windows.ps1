param(
    [string]$Version = "2.1.0"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
Set-Location $RootDir

$PyExe = Join-Path $RootDir "python\python.exe"
if (-not (Test-Path $PyExe)) {
    $PyExe = "python"
}

Write-Host "[build_windows] Using Python: $PyExe"
& $PyExe -m PyInstaller --version 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[build_windows] Installing pyinstaller into runtime..."
    & $PyExe -m pip install "pyinstaller>=6.10.0"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install PyInstaller"
    }
}

$ReleaseWinDir = Join-Path $RootDir "release\windows"
New-Item -ItemType Directory -Force -Path $ReleaseWinDir | Out-Null

$DistAppDir = Join-Path $ReleaseWinDir "AntigravityWeChatBridge"
$WorkDir = Join-Path $RootDir "build\pyinstaller-win"
if (Test-Path $DistAppDir) { Remove-Item -Recurse -Force $DistAppDir }
if (Test-Path $WorkDir) { Remove-Item -Recurse -Force $WorkDir }

& $PyExe -m PyInstaller `
    --noconfirm `
    --clean `
    --workpath $WorkDir `
    --distpath $ReleaseWinDir `
    (Join-Path $RootDir "packaging\agy-wechat-bridge.spec")

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

# Verify zero live user data leakage into release/windows/
$ForbiddenPaths = @(
    "config\config.json",
    "config\sessions.json",
    "GEMINI.md",
    "bridge.log",
    "data",
    "memes"
)
foreach ($rel in $ForbiddenPaths) {
    $p1 = Join-Path $DistAppDir $rel
    $p2 = Join-Path (Join-Path $DistAppDir "_internal") $rel
    if ((Test-Path $p1) -or (Test-Path $p2)) {
        throw "Forbidden live file/dir leaked into bundle: $rel"
    }
}

$ZipPath = Join-Path $ReleaseWinDir "AntigravityWeChatBridge-windows-x64.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $DistAppDir -DestinationPath $ZipPath -CompressionLevel Optimal

Write-Host "[build_windows] Success: $DistAppDir"
Write-Host "[build_windows] Zip Archive: $ZipPath"
