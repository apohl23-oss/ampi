; Inno Setup script for the Windows installer (built by .github/workflows/release.yml).
; Installs per user without admin rights into %LOCALAPPDATA%\Programs\AMPI.
; Local build:  pyinstaller packaging/ampi.spec --noconfirm  then  iscc /DAppVersion=0.2.0 packaging\windows\ampi.iss

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppURL
  #define AppURL "https://github.com/apohl23-oss/AMPI---Ai-Multi-Printer-Interface"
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

[Tasks]
Name: "autostart"; Description: "Start AMPI automatically when I sign in to Windows"; Flags: checkedonce
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: checkedonce

[Files]
Source: "..\..\dist\AMPI\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\AMPI"; Filename: "{app}\ampiw.exe"; Parameters: "open"
Name: "{userdesktop}\AMPI"; Filename: "{app}\ampiw.exe"; Parameters: "open"; Tasks: desktopicon
Name: "{userstartup}\AMPI"; Filename: "{app}\ampiw.exe"; Parameters: "serve --log-file"; Tasks: autostart

[Run]
Filename: "{app}\ampiw.exe"; Parameters: "open"; Description: "{cm:LaunchProgram,AMPI}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /F /IM ampiw.exe /IM ampi.exe /T"; Flags: runhidden; RunOnceId: "StopAMPI"
