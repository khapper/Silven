; Inno Setup 6 script for Silven (per-user install, no admin required)
; Build first with build_exe.bat -> dist\Silven\, then run installer\build_installer.bat

#define MyAppName "Silven"
#ifndef MyAppVersion
  #define MyAppVersion "1.2.3"
#endif
#define MyAppPublisher "khapper"
#define MyAppURL "https://github.com/khapper/Silven"
#define MyAppExeName "Silven.exe"

[Setup]
AppId={{7B6F1A4C-9E3A-4D82-A2B5-6C1D4F8E9A12}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=Silven-Setup-{#MyAppVersion}
SetupIconFile=..\silven\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "registerapps"; Description: "Register Silven in Windows Default Apps (enables distinct Video / Audio / Photo icons)"; GroupDescription: "Windows integration:"

[Files]
Source: "..\dist\Silven\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--register"; Flags: runhidden waituntilterminated; Tasks: registerapps
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--unregister"; RunOnceId: "SilvenUnregister"; Flags: runhidden waituntilterminated
