; CastForge Studio installer (Inno Setup 6). build_installer.bat runs this for you.
#ifndef MyAppVersion
  #define MyAppVersion "2.0.0"
#endif

[Setup]
AppId={{8C5B7E2A-4F1D-4B8E-9C3A-6E2D1F0A7B91}
AppName=CastForge Studio
AppVersion={#MyAppVersion}
AppVerName=CastForge Studio {#MyAppVersion}
AppPublisher=CastForge
DefaultDirName={autopf}\CastForge Studio
DefaultGroupName=CastForge Studio
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
OutputDir=installer
OutputBaseFilename=CastForge-Setup-{#MyAppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\CastForge.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Per-user install by default: no admin prompt, so updates install silently.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
AppMutex=CastForgeStudioMutex
CloseApplications=force
RestartApplications=no

[InstallDelete]
; remove the previous version's libraries so updates never mix old and new files
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\CastForge\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Icons]
Name: "{autoprograms}\CastForge Studio"; Filename: "{app}\CastForge.exe"
Name: "{autodesktop}\CastForge Studio"; Filename: "{app}\CastForge.exe"; Tasks: desktopicon

[Run]
; normal install: optional "Launch" checkbox. Silent update: restart the app automatically.
Filename: "{app}\CastForge.exe"; Description: "Launch CastForge Studio"; Flags: nowait postinstall skipifsilent
Filename: "{app}\CastForge.exe"; Flags: nowait skipifnotsilent runasoriginaluser
