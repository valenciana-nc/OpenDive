[Setup]
AppId={{8B334C83-516F-403E-A398-45B36463079D}
AppName=OpenDive
AppMutex=Local\OpenDive.Desktop.SingleInstance
AppVersion={#Version}
VersionInfoVersion={#Version}.0
AppPublisher=OpenDive contributors
AppPublisherURL=https://github.com/valenciana-nc/OpenDive
AppSupportURL=https://github.com/valenciana-nc/OpenDive/issues
AppUpdatesURL=https://github.com/valenciana-nc/OpenDive/releases
DefaultDirName={localappdata}\Programs\OpenDive
DefaultGroupName=OpenDive
DisableProgramGroupPage=yes
AllowNoIcons=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
SetupIconFile={#Payload}\assets\opendive_logo.ico
UninstallDisplayIcon={app}\OpenDive.exe
OutputBaseFilename=OpenDiveSetup-x64
Compression=lzma2/fast
SolidCompression=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

; Program files of the previous version. Settings, logs and voice models are kept.
[InstallDelete]
Type: filesandordirs; Name: "{app}\opendive"
Type: filesandordirs; Name: "{app}\runtime"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Excludes: "__pycache__\*,*.pyc,*.pyo"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\OpenDive"; Filename: "{app}\OpenDive.exe"; WorkingDir: "{app}"; AppUserModelID: "OpenDive.Desktop"
Name: "{autodesktop}\OpenDive"; Filename: "{app}\OpenDive.exe"; WorkingDir: "{app}"; Tasks: desktopicon; AppUserModelID: "OpenDive.Desktop"

[Run]
Filename: "{app}\OpenDive.exe"; Description: "Launch OpenDive"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\.env"
Type: files; Name: "{app}\.env.*.tmp"
Type: filesandordirs; Name: "{app}\logs"
Type: files; Name: "{localappdata}\OpenDive\auth.dpapi"
Type: files; Name: "{localappdata}\OpenDive\signed_out"
Type: files; Name: "{localappdata}\OpenDive\shortcuts-created"
Type: files; Name: "{localappdata}\OpenDive\.env"
Type: filesandordirs; Name: "{localappdata}\OpenDive\logs"
Type: dirifempty; Name: "{localappdata}\OpenDive"
