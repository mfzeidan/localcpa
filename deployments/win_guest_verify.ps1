<#
.SYNOPSIS
  Zero-Python Windows 11 end-to-end verification suite for LocalCPA Desktop installers.

.DESCRIPTION
  Runs inside a Windows guest (e.g. UTM Windows 11 VM) with NO Python required.
  Verifies user-scope Inno Setup installation (%LOCALAPPDATA%\Programs\LocalCPA, zero UAC),
  Start Menu & Desktop shortcuts, --check-only (optional [window=native]), doctor JSON,
  raw UTF-8 smart-quote MCP JSON-RPC, windowed LocalCPA.exe live HTTP/favicon/seed-demo/
  workpapers.xlsx/packet.zip flows, and clean /api/shutdown with zero orphan processes.
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallerPath,

    [string]$TargetUser = "",

    [switch]$RequireNative,

    [switch]$LaunchGuiAfter,

    [switch]$TestUninstall,

    [int]$Port = 18742
)

$ErrorActionPreference = "Stop"

# Auto-detect the primary non-system Windows user when invoked from QEMU Guest Agent (SYSTEM)
if (-not $TargetUser) {
    $candidates = Get-ChildItem "C:\Users" -Directory |
        Where-Object { $_.Name -notin @("Public", "Default", "Default User", "All Users") } |
        Select-Object -ExpandProperty Name
    if ($candidates) {
        $TargetUser = @($candidates)[0]
    } else {
        $TargetUser = $env:USERNAME
    }
}

$UserHome = "C:\Users\$TargetUser"
$InstallDir = "$UserHome\AppData\Local\Programs\LocalCPA"
$WorkDir = "$UserHome\LocalCPA-Test"
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null

Write-Host "=== LocalCPA Windows Zero-Python VM Verification ==="
$osInfo = Get-CimInstance Win32_OperatingSystem
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
$wv2Reg = Get-ItemProperty "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" -ErrorAction SilentlyContinue
if (-not $wv2Reg) {
    $wv2Reg = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" -ErrorAction SilentlyContinue
}
Write-Host "OS:              $($osInfo.Caption) ($($osInfo.Version))"
Write-Host "Target User:     $TargetUser ($UserHome)"
Write-Host "Python Present:  $([bool]$pyCmd)"
Write-Host "WebView2 Runtime:$($wv2Reg.pv)"
Write-Host "Installer:       $InstallerPath"

if (-not (Test-Path $InstallerPath)) {
    throw "Installer not found at $InstallerPath"
}

# 1. Silent user-scope Inno Setup install in TargetUser's interactive session (zero UAC)
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$LogFile = "$WorkDir\install_$Stamp.log"

$InstallerName = [System.IO.Path]::GetFileNameWithoutExtension($InstallerPath)
$InstallCmd = "`"$InstallerPath`" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /TASKS=desktopicon /LOG=`"$LogFile`""

$TaskName = "LocalCPA_VM_Install"
schtasks /Create /TN $TaskName /SC ONCE /ST 00:00 /RU $TargetUser /IT /TR $InstallCmd /F | Out-Null
schtasks /Run /TN $TaskName | Out-Null

$installed = $false
for ($i = 0; $i -lt 160; $i++) {
    Start-Sleep -Milliseconds 500
    # Wait for Inno Setup's /LOG file to reach "Log closed." so in-place upgrades over
    # an already-installed LocalCPA.exe never exit the loop prematurely.
    if (Test-Path $LogFile) {
        $tail = (Get-Content $LogFile -Tail 5 -ErrorAction SilentlyContinue) -join "`n"
        if ($tail -match "Log closed") {
            $installed = (Test-Path "$InstallDir\LocalCPA.exe") -and (Test-Path "$InstallDir\LocalCPA-mcp.exe")
            break
        }
    }
}
schtasks /Delete /TN $TaskName /F 2>$null | Out-Null

if (-not $installed) {
    Write-Host "ERROR: Installer did not finish cleanly within 80s."
    if (Test-Path $LogFile) { Get-Content $LogFile -Tail 40 }
    exit 1
}

$GuiExe = "$InstallDir\LocalCPA.exe"
$McpExe = "$InstallDir\LocalCPA-mcp.exe"
$DesktopLnk = "$UserHome\Desktop\LocalCPA.lnk"
$StartMenuLnk = "$UserHome\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\LocalCPA.lnk"

Write-Host "[PASS] 1. User-scope install -> $InstallDir"
Write-Host "          LocalCPA.exe=$(Test-Path $GuiExe) LocalCPA-mcp.exe=$(Test-Path $McpExe) DesktopLnk=$(Test-Path $DesktopLnk) StartMenuLnk=$(Test-Path $StartMenuLnk)"
if (-not (Test-Path $DesktopLnk) -or -not (Test-Path $StartMenuLnk)) {
    throw "Expected Desktop and Start Menu shortcuts were not created!"
}

# 2. --check-only (and optional [window=native] enforcement for v0.5.6+)
$chk = (& $McpExe --check-only) -join "`n"
if ($LASTEXITCODE -ne 0) { throw "LocalCPA-mcp.exe --check-only failed (exit=$LASTEXITCODE): $chk" }
Write-Host "[PASS] 2. --check-only -> $chk"
if ($RequireNative -and ($chk -notmatch "\[window=native\]")) {
    throw "Expected [window=native] in --check-only output, got: $chk"
}

# 3. doctor --no-probe
$docJson = (& $McpExe doctor --no-probe) -join "`n"
if ($LASTEXITCODE -ne 0) { throw "doctor failed (exit=$LASTEXITCODE)" }
$doc = $docJson | ConvertFrom-Json
if (-not $doc.frozen_binary) { throw "Expected frozen_binary=true in doctor JSON" }
if (-not $doc.pdf_intake_installed) { throw "Expected pdf_intake_installed=true in Windows desktop build" }
Write-Host "[PASS] 3. doctor -> version=$($doc.version) frozen=$($doc.frozen_binary) pdf_intake=$($doc.pdf_intake_installed)"

# 4. Raw UTF-8 smart-quote MCP JSON-RPC (proves cp1252 fix on real Windows without Python!)
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $McpExe
$psi.Arguments = "mcp --profile full"
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
$psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
$psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
$p = [System.Diagnostics.Process]::Start($psi)
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$sw = New-Object System.IO.StreamWriter($p.StandardInput.BaseStream, $utf8NoBom)
$em = [char]0x2014
$sq = [char]0x2019
$sw.WriteLine("{`"jsonrpc`":`"2.0`",`"id`":1,`"method`":`"initialize`",`"params`":{`"protocolVersion`":`"2024-11-05`",`"capabilities`":{},`"clientInfo`":{`"name`":`"win11${em}vm${sq}s`",`"version`":`"1.0`"}}}")
$sw.WriteLine("{`"jsonrpc`":`"2.0`",`"id`":2,`"method`":`"tools/list`",`"params`":{}}")
$sw.Flush()
$sw.Close()
$stdout = $p.StandardOutput.ReadToEnd()
$stderr = $p.StandardError.ReadToEnd()
if (-not $p.WaitForExit(15000)) {
    $p.Kill()
    throw "LocalCPA-mcp.exe mcp timed out!"
}
$lines = $stdout -split "`r?`n" | Where-Object { $_.Trim() -ne "" }
if ($lines.Count -lt 2) { throw "Expected 2 JSON-RPC frames on stdout, got $($lines.Count)" }
$toolsResp = $lines[1] | ConvertFrom-Json
$toolNames = @($toolsResp.result.tools | ForEach-Object { $_.name })
if ($p.ExitCode -ne 0 -or $toolNames.Count -lt 70 -or ($toolNames -notcontains "split_1099b_statement")) {
    throw "MCP JSON-RPC check failed (exit=$($p.ExitCode), tools=$($toolNames.Count))"
}
Write-Host "[PASS] 4. UTF-8 MCP JSON-RPC -> tools=$($toolNames.Count) stderr=$($stderr.Trim())"

# 5. Real windowed LocalCPA.exe live HTTP E2E (health, favicon, seed-demo, .xlsx, .zip, clean /api/shutdown)
$SmokeData = "$WorkDir\smoke-data"
if (Test-Path $SmokeData) { Remove-Item $SmokeData -Recurse -Force }
$proc = Start-Process -FilePath $GuiExe -ArgumentList "--no-browser", "--port", "$Port", "--data-dir", $SmokeData -PassThru
try {
    $base = "http://127.0.0.1:$Port"
    $ready = $false
    for ($i = 0; $i -lt 40; $i++) {
        try {
            $h = Invoke-RestMethod -Uri "$base/api/health" -TimeoutSec 2
            if ($h.ok -and $h.allow_shutdown) { $ready = $true; break }
        } catch {
            Start-Sleep -Milliseconds 250
        }
    }
    if (-not $ready) { throw "Windowed LocalCPA.exe failed to answer $base/api/health" }

    $fav = Invoke-WebRequest -Uri "$base/static/favicon.ico" -UseBasicParsing -TimeoutSec 2
    if ($fav.StatusCode -ne 200) { throw "Favicon returned HTTP $($fav.StatusCode)" }

    $idx = (Invoke-WebRequest -Uri "$base/" -UseBasicParsing -TimeoutSec 5).Content
    $m = [regex]::Match($idx, 'meta name="local-cpa-token" content="([^"]+)"')
    if (-not $m.Success) { throw "Could not extract session token from / HTML" }
    $tok = $m.Groups[1].Value
    $hdrs = @{
        "X-LocalCPA-Token" = $tok
        "Origin"           = $base
        "Content-Type"     = "application/json"
    }

    $seed = Invoke-RestMethod -Uri "$base/api/smb/seed-demo" -Method Post -Headers $hdrs -Body '{"slug":"apex-plumbing-demo","overwrite":true}'
    $xlsxPath = "$WorkDir\apex_workpapers.xlsx"
    Invoke-WebRequest -Uri "$base/api/smb/reports/workpapers.xlsx?slug=apex-plumbing-demo&tax_year=2026" -Headers @{ "X-LocalCPA-Token" = $tok } -OutFile $xlsxPath -UseBasicParsing
    $xlsxBytes = [System.IO.File]::ReadAllBytes($xlsxPath)
    if ($xlsxBytes.Length -lt 1000 -or $xlsxBytes[0] -ne 0x50 -or $xlsxBytes[1] -ne 0x4B) {
        throw "Invalid workpapers.xlsx response ($($xlsxBytes.Length) bytes)"
    }

    $pkt = Invoke-RestMethod -Uri "$base/api/smb/packet" -Method Post -Headers $hdrs -Body '{"slug":"apex-plumbing-demo","tax_year":2026}'
    $zipPath = "$WorkDir\apex_packet.zip"
    Invoke-WebRequest -Uri "$base/api/smb/packet/download?slug=apex-plumbing-demo&tax_year=2026" -Headers @{ "X-LocalCPA-Token" = $tok } -OutFile $zipPath -UseBasicParsing
    $zipBytes = [System.IO.File]::ReadAllBytes($zipPath)
    if ($zipBytes.Length -lt 1000 -or $zipBytes[0] -ne 0x50 -or $zipBytes[1] -ne 0x4B) {
        throw "Invalid packet.zip response ($($zipBytes.Length) bytes)"
    }

    Write-Host "[PASS] 5. Live HTTP E2E -> favicon=200 seed_files=$($pkt.file_count) xlsx=$($xlsxBytes.Length)B zip=$($zipBytes.Length)B"

    # Clean shutdown via /api/shutdown
    try {
        Invoke-RestMethod -Uri "$base/api/shutdown" -Method Post -Headers $hdrs -Body "{}" -TimeoutSec 2 | Out-Null
    } catch {
        # Socket may close immediately as server exits
    }
    if (-not $proc.WaitForExit(5000)) {
        throw "LocalCPA.exe did not exit cleanly within 5s of /api/shutdown!"
    }
    Write-Host "[PASS] 6. Clean /api/shutdown -> exited=$($proc.HasExited) code=$($proc.ExitCode)"
} finally {
    if ($proc -and -not $proc.HasExited) {
        Stop-Process -Id $proc.Id -Force
    }
}

# Verify zero orphan LocalCPA processes remain
$orphans = Get-Process -Name "LocalCPA*" -ErrorAction SilentlyContinue
if ($orphans) {
    throw "Orphan LocalCPA processes still running: $($orphans.ProcessName -join ', ')"
}
Write-Host "[PASS] 7. Zero orphan LocalCPA processes"

if ($TestUninstall) {
    $uninst = "$InstallDir\unins000.exe"
    if (-not (Test-Path $uninst)) { throw "Uninstaller not found at $uninst" }
    $uTask = "LocalCPA_VM_Uninstall"
    schtasks /Create /TN $uTask /SC ONCE /ST 00:00 /RU $TargetUser /IT /TR "`"$uninst`" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART" /F | Out-Null
    schtasks /Run /TN $uTask | Out-Null
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        if (-not (Test-Path "$InstallDir\LocalCPA.exe")) { break }
    }
    schtasks /Delete /TN $uTask /F 2>$null | Out-Null
    if (Test-Path "$InstallDir\LocalCPA.exe") { throw "Uninstall did not remove LocalCPA.exe!" }
    Write-Host "[PASS] 8. Clean silent uninstall verified"
}

if ($LaunchGuiAfter -and (Test-Path $GuiExe)) {
    $gTask = "LocalCPA_VM_LaunchGUI"
    schtasks /Create /TN $gTask /SC ONCE /ST 00:00 /RU $TargetUser /IT /TR "`"$GuiExe`"" /F | Out-Null
    schtasks /Run /TN $gTask | Out-Null
    Start-Sleep -Seconds 2
    schtasks /Delete /TN $gTask /F 2>$null | Out-Null
    Write-Host "[INFO] Launched LocalCPA.exe interactively in $TargetUser's desktop session."
}

Write-Host "=== ALL WINDOWS 11 ZERO-PYTHON VM CHECKS PASSED ==="
