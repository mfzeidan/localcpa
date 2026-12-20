# Build reproducible Windows LocalCPA.exe + LocalCPA-mcp.exe bundle (and optional Inno Setup installer).
# Requires a build-only venv with PyInstaller installed (never added to runtime deps).
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RootDir

$PythonBin = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } else { "python" }
$AppVersion = (& $PythonBin -c "import sys; sys.path.insert(0, 'src'); import local_cpa; print(local_cpa.__version__)").Trim()
Write-Host "Building LocalCPA v$AppVersion for Windows..."

& $PythonBin -m PyInstaller --clean --noconfirm packaging/local_cpa.spec

$GuiExe = Join-Path $RootDir "dist\LocalCPA\LocalCPA.exe"
$McpExe = Join-Path $RootDir "dist\LocalCPA\LocalCPA-mcp.exe"
Write-Host "Built $GuiExe and $McpExe"

# Smoke-test loopback startup and MCP CLI without opening a browser
& $McpExe --check-only
& $McpExe 1099b --help | Out-Null

if ($env:WINDOWS_SIGN_CERT) {
    foreach ($Bin in @($GuiExe, $McpExe)) {
        signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 `
            /f $env:WINDOWS_SIGN_CERT /p $env:WINDOWS_SIGN_PASSWORD $Bin
    }
}

$Iscc = Get-Command iscc -ErrorAction SilentlyContinue
if ($Iscc) {
    & $Iscc.Source "/DAppVersion=$AppVersion" "packaging\localcpa_windows.iss"
    $SetupExe = Join-Path $RootDir "dist\LocalCPA-Setup-$AppVersion-win64.exe"
    if ($env:WINDOWS_SIGN_CERT -and (Test-Path $SetupExe)) {
        signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 `
            /f $env:WINDOWS_SIGN_CERT /p $env:WINDOWS_SIGN_PASSWORD $SetupExe
    }
    if (Test-Path $SetupExe) {
        Get-FileHash -Algorithm SHA256 $SetupExe
    }
}

Get-FileHash -Algorithm SHA256 $GuiExe, $McpExe
