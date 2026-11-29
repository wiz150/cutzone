#define MyAppName "CutZone"
#define MyAppVersion "1.0"
#define MyAppPublisher "wiz150"
#define MyAppURL "https://github.com/wiz150/cutzone"

[Setup]
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
OutputDir=installer\Output
OutputBaseFilename=CutZone-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE.txt

[Files]
Source: "stage\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\cutzone.bat"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\cutzone.bat"

[Run]
Filename: "{app}\cutzone.bat"; Description: "Jalankan {#MyAppName}"; Flags: postinstall skipifsilent
