[Setup]
AppId=Dottttt.LocalAssistant
AppName=Dottttt Local Assistant
AppVersion=0.2.0-dev
AppPublisher=Dottttt contributors
DefaultDirName={localappdata}\Programs\Dottttt
DefaultGroupName=Dottttt
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\Dottttt.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
OutputDir=..\windows-output
OutputBaseFilename=Dottttt-Setup-x64
CloseApplications=yes
RestartApplications=no
DisableWelcomePage=no

[Files]
Source: "..\windows-output\bundle\Dottttt\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Dottttt"; Filename: "{app}\Dottttt.exe"
Name: "{group}\Dottttt Web"; Filename: "{app}\Dottttt.exe"; Parameters: "--web"
Name: "{group}\Uninstall Dottttt"; Filename: "{uninstallexe}"

; Runtime databases and generated documents are outside {app}. Never delete
; them during install, upgrade or uninstall. No service/task/registry autorun.
