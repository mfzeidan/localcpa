; User-scope Inno Setup installer for LocalCPA Desktop (Windows 10/11 x64).
; Installs strictly to {localappdata}\Programs\LocalCPA with NO UAC admin prompt required,
; so CPAs on locked-down firm laptops can install and launch immediately.
;
; Build (after running packaging/build_windows.ps1):
;   iscc /DAppVersion=0.5.4 packaging\localcpa_windows.iss

#ifndef AppVersion
  #define AppVersion "0.5.4"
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
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=LocalCPA-Setup-{#AppVersion}-win64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=LocalCPA

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\LocalCPA\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\LocalCPA"; Filename: "{app}\LocalCPA.exe"; Comment: "LocalCPA Offline CPA Workbench (127.0.0.1 only)"
Name: "{autodesktop}\LocalCPA"; Filename: "{app}\LocalCPA.exe"; Tasks: desktopicon; Comment: "LocalCPA Offline CPA Workbench (127.0.0.1 only)"

[Run]
Filename: "{app}\LocalCPA.exe"; Description: "Launch LocalCPA Offline Workbench now"; Flags: nowait postinstall skipifsilent
