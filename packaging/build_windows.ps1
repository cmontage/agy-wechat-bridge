param(
    [ValidateSet("x86_64", "arm64")]
    [string]$Arch = "x86_64",
    [string]$Target = ""
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
Set-Location $RootDir

if (-not $Target) {
    $Target = if ($Arch -eq "arm64") { "aarch64-pc-windows-msvc" } else { "x86_64-pc-windows-msvc" }
}

Write-Host "[build_windows] Building React frontend (dist-web/)..."
npm run build
if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }

Write-Host "[build_windows] Compiling Rust Tauri release binary for $Target..."
$installedTargets = rustup target list --installed
if (-not ($installedTargets -contains $Target)) {
    rustup target add $Target
}

cargo build --manifest-path "src-tauri\Cargo.toml" --release --features custom-protocol --target $Target
if ($LASTEXITCODE -ne 0) { throw "Cargo release build failed for $Target" }

$BinSrc = Join-Path $RootDir "src-tauri\target\$Target\release\agy-wechat-bridge.exe"
if (-not (Test-Path $BinSrc)) {
    throw "Built binary not found: $BinSrc"
}

$ReleaseWinDir = Join-Path $RootDir "release\windows"
$StageRoot = Join-Path $ReleaseWinDir "agy-wechat-bridge-windows-$Arch"
$AppDir = Join-Path $StageRoot "agy-wechat-bridge"
New-Item -ItemType Directory -Force -Path $ReleaseWinDir | Out-Null
if (Test-Path $StageRoot) { Remove-Item -Recurse -Force $StageRoot }
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null

Copy-Item -Force $BinSrc (Join-Path $AppDir "agy-wechat-bridge.exe")

# Ensure zero live user data leaked
$Forbidden = @("config\config.json", "config\sessions.json", "GEMINI.md", "bridge.log", "data", "memes")
foreach ($rel in $Forbidden) {
    if (Test-Path (Join-Path $AppDir $rel)) {
        throw "Forbidden live user artifact leaked into bundle: $rel"
    }
}

$ZipPath = Join-Path $ReleaseWinDir "agy-wechat-bridge-windows-$Arch.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $AppDir -DestinationPath $ZipPath -CompressionLevel Optimal

Write-Host "[build_windows] Unpacked dir (for single-layer GH Artifact): $StageRoot"
Write-Host "[build_windows] Zip Archive (for GH Release / local release): $ZipPath"
