; User-scope Inno Setup installer for LocalCPA Desktop (Windows 10/11 x64).
; Installs strictly to {localappdata}\Programs\LocalCPA with NO UAC admin prompt required,
; so CPAs on locked-down firm laptops can install, upgrade, and uninstall cleanly.
;
; Build (after running packaging/build_windows.ps1):
;   iscc /DAppVersion=0.5.5 packaging\localcpa_windows.iss

#ifndef AppVersion
  #define AppVersion "0.5.5"
#endif

[Setup]
AppId={{8D4F6C2B-6C5E-4F18-9A1D-9C65E1B0A742}
AppName=LocalCPA
AppVersion={#AppVersion}
AppPublisher=LocalCPA Contributors
AppPublisherURL=https://github.com/mfzeidan/localcpa
AppSupportURL=https://github.com/mfzeidan/localcpa/issues
DefaultDirName={localappdata}\Programs\LocalCPA
DefaultGroupName=LocalCPA
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=LocalCPA-Setup-{#AppVersion}-win64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=icons\localcpa.ico
UninstallDisplayIcon={app}\LocalCPA.exe
UninstallDisplayName=LocalCPA

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Remove stale PyInstaller runtime DLLs/pyds before extracting an upgraded release
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\LocalCPA\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs restartreplace

[Icons]
Name: "{userprograms}\LocalCPA"; Filename: "{app}\LocalCPA.exe"; Comment: "LocalCPA Offline CPA Workbench (127.0.0.1 only)"
Name: "{userdesktop}\LocalCPA"; Filename: "{app}\LocalCPA.exe"; Tasks: desktopicon; Comment: "LocalCPA Offline CPA Workbench (127.0.0.1 only)"

[Run]
Filename: "{app}\LocalCPA.exe"; Description: "Launch LocalCPA Offline Workbench now"; Flags: nowait postinstall skipifsilent

[Code]
procedure StopRunningLocalCPA();
var
  ResultCode: Integer;
begin
  // Windowless LocalCPA.exe and stdio LocalCPA-mcp.exe do not handle WM_CLOSE;
  // terminate them cleanly before upgrading or uninstalling so _internal\ files are never locked.
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM LocalCPA.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM LocalCPA-mcp.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningLocalCPA();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningLocalCPA();
  Result := True;
end;
