#ifndef AppVersion
  #define AppVersion "0.0.4"
#endif
#ifndef BundleDir
  #define BundleDir "..\build\desktop\dist\PigChrono"
#endif

[Setup]
AppId=Xpg74138.PigChrono
AppName=PigChrono
AppVersion={#AppVersion}
AppPublisher=PigChrono project
AppPublisherURL=https://github.com/Xpg74138/PigChrono
AppSupportURL=https://github.com/Xpg74138/PigChrono/issues
AppUpdatesURL=https://github.com/Xpg74138/PigChrono/releases
DefaultDirName={localappdata}\Programs\PigChrono
DefaultGroupName=PigChrono
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=PigChrono-{#AppVersion}-Windows-x64-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=INSTALLER-NOTICES.txt
SetupIconFile={#BundleDir}\..\..\app.ico
UninstallDisplayIcon={app}\PigChrono.exe
CloseApplications=yes
ChangesAssociations=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\PigChrono"; Filename: "{app}\PigChrono.exe"
Name: "{autodesktop}\PigChrono"; Filename: "{app}\PigChrono.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PigChrono.exe"; Description: "Launch PigChrono"; Flags: nowait postinstall skipifsilent
