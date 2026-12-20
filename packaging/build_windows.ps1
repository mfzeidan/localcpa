# Build reproducible Windows LocalCPA.exe + LocalCPA-mcp.exe bundle (and Inno Setup installer).
# Requires a build-only venv with PyInstaller installed (never added to runtime deps).
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

$RootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RootDir

$PythonBin = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } else { "python" }
$AppVersion = (& $PythonBin -c "import sys; sys.path.insert(0, 'src'); import local_cpa; print(local_cpa.__version__)").Trim()
if ($LASTEXITCODE -ne 0 -or -not $AppVersion) {
    throw "Failed to read local_cpa.__version__."
}
Write-Host "Building LocalCPA v$AppVersion for Windows..."

& $PythonBin -m PyInstaller --clean --noconfirm packaging/local_cpa.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$GuiExe = Join-Path $RootDir "dist\LocalCPA\LocalCPA.exe"
$McpExe = Join-Path $RootDir "dist\LocalCPA\LocalCPA-mcp.exe"
if (-not (Test-Path $GuiExe) -or -not (Test-Path $McpExe)) {
    throw "Expected both $GuiExe and $McpExe after PyInstaller build."
}
Write-Host "Built $GuiExe and $McpExe"

# Smoke-test loopback startup and MCP CLI without opening a browser
& $McpExe --check-only
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $McpExe 1099b --help | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($env:WINDOWS_SIGN_CERT) {
    foreach ($Bin in @($GuiExe, $McpExe)) {
        signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 `
            /f $env:WINDOWS_SIGN_CERT /p $env:WINDOWS_SIGN_PASSWORD $Bin
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
}

# Locate Inno Setup compiler (PATH or standard Program Files install locations)
$IsccPath = $null
$IsccCmd = Get-Command iscc -ErrorAction SilentlyContinue
if ($IsccCmd) {
    $IsccPath = $IsccCmd.Source
} else {
    foreach ($Candidate in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles}\Inno Setup 6\ISCC.exe"
    )) {
        if ($Candidate -and (Test-Path $Candidate)) {
            $IsccPath = $Candidate
            break
        }
    }
}

if ($IsccPath) {
    Write-Host "Compiling Inno Setup installer with $IsccPath..."
    & $IsccPath "/DAppVersion=$AppVersion" "packaging\localcpa_windows.iss"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $SetupExe = Join-Path $RootDir "dist\LocalCPA-Setup-$AppVersion-win64.exe"
    if (-not (Test-Path $SetupExe)) {
        throw "Inno Setup succeeded but $SetupExe was not produced."
    }
    if ($env:WINDOWS_SIGN_CERT) {
        signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 `
            /f $env:WINDOWS_SIGN_CERT /p $env:WINDOWS_SIGN_PASSWORD $SetupExe
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    Get-FileHash -Algorithm SHA256 $SetupExe
} elseif ($env:REQUIRE_INNO_SETUP -eq "1") {
    throw "REQUIRE_INNO_SETUP=1 was set, but Inno Setup (ISCC.exe) was not found!"
} else {
    Write-Warning "Inno Setup (ISCC.exe) not found; skipping Windows installer build."
}

Get-FileHash -Algorithm SHA256 $GuiExe, $McpExe
