; Inno Setup script for the Windows installer (built by .github/workflows/release.yml).
; Installs per user without admin rights into %LOCALAPPDATA%\Programs\AMPI.
; Local build:  pyinstaller packaging/ampi.spec --noconfirm  then  iscc /DAppVersion=0.2.0 packaging\windows\ampi.iss

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppURL
  #define AppURL "https://github.com/apohl23-oss/ampi"
#endif

[Setup]
AppId={{8C1E7A52-3F0B-4B8E-9D3A-5A1F0B7C2E11}
AppName=AMPI
AppVersion={#AppVersion}
AppVerName=AMPI {#AppVersion}
AppPublisher=AMPI contributors
AppPublisherURL={#AppURL}
DefaultDirName={localappdata}\Programs\AMPI
DefaultGroupName=AMPI
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; ampiw.exe has no window, so Restart Manager cannot ask it to close: force ends the AMPI that uses files in {app}
; (the interactive setup asks first). With the default, a setup started by hand while AMPI ran in the background
; aborted and rolled back when silent and could not close AMPI when interactive. The updater's AMPI exits first.
CloseApplications=force
OutputDir=..\..\dist
OutputBaseFilename=AMPI-Setup-{#AppVersion}
SetupIconFile=..\icons\ampi.ico
UninstallDisplayIcon={app}\ampiw.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\..\LICENSE

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[CustomMessages]
english.AutostartTask=Start AMPI automatically when I sign in to Windows
german.AutostartTask=AMPI automatisch starten, wenn ich mich bei Windows anmelde
; The language code AMPI uses for the setup's language (see [INI])
english.AmpiLanguage=en
german.AmpiLanguage=de

[Tasks]
Name: "autostart"; Description: "{cm:AutostartTask}"; Flags: checkedonce
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: checkedonce

; An update installs over the old version: the bundle is emptied first, so a file the new version no longer has
; (a module, a library, an old script of the web UI) does not stay behind. Nothing of the user's is in it: the data
; folder is elsewhere, and ampi-setup.ini and the uninstaller sit beside it in {app}.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\AMPI\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\AMPI"; Filename: "{app}\ampiw.exe"; Parameters: "open"
Name: "{userdesktop}\AMPI"; Filename: "{app}\ampiw.exe"; Parameters: "open"; Tasks: desktopicon
Name: "{userstartup}\AMPI"; Filename: "{app}\ampiw.exe"; Parameters: "serve --log-file"; Tasks: autostart

; The language this setup ran in: AMPI starts in it while its own language setting is "auto" (ampi/i18n.py).
; A silent update keeps it, because Setup reuses the language of the previous installation (UsePreviousLanguage).
[INI]
Filename: "{app}\ampi-setup.ini"; Section: "setup"; Key: "language"; String: "{cm:AmpiLanguage}"

[UninstallDelete]
Type: files; Name: "{app}\ampi-setup.ini"

[Run]
Filename: "{app}\ampiw.exe"; Parameters: "open"; Description: "{cm:LaunchProgram,AMPI}"; Flags: nowait postinstall skipifsilent

[Code]
// Uninstalling ends only the AMPI that runs from this installation's folder, so that its files can be removed;
// another copy (a second installation, a development checkout) keeps running. taskkill cannot filter by folder,
// so PowerShell asks WMI, which also sees the path of 64-bit processes from this 32-bit uninstaller.
procedure StopThisAmpi();
var
  Folder: String;
  ResultCode: Integer;
begin
  Folder := ExpandConstant('{app}') + '\';
  StringChangeEx(Folder, '''', '''''', True);   // PowerShell doubles a quote inside a quoted string
  Exec('powershell.exe',
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "' +
    'Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq ''ampi.exe'' -or $_.Name -eq ''ampiw.exe'') -and ' +
    '$_.ExecutablePath -and $_.ExecutablePath.StartsWith(''' + Folder + ''', [StringComparison]::OrdinalIgnoreCase) } | ' +
    'ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; ' +
    'Wait-Process -Id $_.ProcessId -Timeout 10 -ErrorAction SilentlyContinue }"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopThisAmpi();
end;
