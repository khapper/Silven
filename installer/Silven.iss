; Inno Setup 6 script for Silven (per-user install, no admin required)
; Build first with build_exe.bat -> dist\Silven\, then run installer\build_installer.bat

#define MyAppName "Silven"
#ifndef MyAppVersion
  #define MyAppVersion "1.2.9"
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
DefaultDirName={autopf}\{#MyAppName}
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
CloseApplications=no
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
english.CloseSilven=Save your work, exit Silven (including the tray app), then retry. If Silven is closed, check write access to the installation folder.
russian.CloseSilven=Сохраните работу, закройте Silven, включая значок в трее, и повторите установку. Если Silven уже закрыт, проверьте права на запись в папку установки.
english.WinIntegration=Windows integration:
russian.WinIntegration=Интеграция с Windows:
english.RegisterAppsTask=Register Silven in Windows Default Apps (lets you assign MP4, MKV, MP3, JPG… to Silven)
russian.RegisterAppsTask=Добавить Silven в «Приложения по умолчанию» (чтобы назначить на MP4, MKV, MP3, JPG…)
english.RegisteringAppsMsg=Registering Silven file associations in Windows…
russian.RegisteringAppsMsg=Регистрация форматов Silven в Windows…
english.OpenDefaultApps=Open Windows Default Apps to assign file types (MP4, MKV, …)
russian.OpenDefaultApps=Открыть «Приложения по умолчанию» для выбора форматов (MP4, MKV, …)

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "registerapps"; Description: "{cm:RegisterAppsTask}"; GroupDescription: "{cm:WinIntegration}"

[Files]
Source: "..\dist\Silven\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--register"; StatusMsg: "{cm:RegisteringAppsMsg}"; Flags: runhidden waituntilterminated runasoriginaluser; Tasks: registerapps
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent runasoriginaluser
Filename: "ms-settings:defaultapps?registeredAppUser={#MyAppName}"; Description: "{cm:OpenDefaultApps}"; Flags: shellexec nowait postinstall skipifsilent runasoriginaluser; Tasks: registerapps

[UninstallRun]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--unregister"; RunOnceId: "SilvenUnregister"; Flags: runhidden waituntilterminated

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExePath: String;
  Probe: TFileStream;
begin
  Result := '';
  ExePath := ExpandConstant('{app}\{#MyAppExeName}');
  if FileExists(ExePath) then
  begin
    try
      Probe := TFileStream.Create(ExePath, fmOpenReadWrite or fmShareExclusive);
      Probe.Free;
    except
      Result := CustomMessage('CloseSilven');
    end;
  end;
end;
