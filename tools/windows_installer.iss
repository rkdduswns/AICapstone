; UTF-8: per-user installer for the same verified files as the portable package.
#ifndef ProductVersion
  #error ProductVersion must be supplied by build_windows_installer.py
#endif
#define Payload "..\dist\강써치-Windows-x64"

[Setup]
AppId=GangSearch.Desktop
AppName=강써치
AppVersion={#ProductVersion}
DefaultDirName={localappdata}\Programs\GangSearch
DefaultGroupName=강써치
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\강써치-Client.exe
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
OutputDir=..\dist
OutputBaseFilename=강써치-설치

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Files]
Source: "{#Payload}\강써치-Client.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\강써치-Backend.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\HISTORY-LINKING.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\BUILD.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\SHA256SUMS.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\setup_ollama_windows.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\browser-extension\*"; DestDir: "{app}\browser-extension"; Flags: ignoreversion recursesubdirs
Source: "{#Payload}\models\multilingual-e5-small\*"; DestDir: "{app}\models\multilingual-e5-small"; Flags: ignoreversion

[Icons]
Name: "{group}\강써치"; Filename: "{app}\강써치-Client.exe"; WorkingDir: "{app}"
Name: "{group}\강써치 초기 설정"; Filename: "{app}\강써치-Client.exe"; Parameters: "--setup"; WorkingDir: "{app}"

[Run]
Filename: "{app}\강써치-Client.exe"; Parameters: "--setup"; WorkingDir: "{app}"; Description: "강써치 초기 설정 시작"; Flags: postinstall nowait skipifsilent
