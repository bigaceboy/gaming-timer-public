; Inno Setup script for Gaming Timer Desktop Agent
; Build via: ISCC /DMyAppVersion=1.0.0 /DMyBundleDir="...\dist\desktop-agent-bundle" /DMyOutputDir="...\dist\installer" installer\GamingTimerDesktopAgent.iss

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif

#ifndef MyBundleDir
  #define MyBundleDir "dist\\desktop-agent-bundle"
#endif

#ifndef MyOutputDir
  #define MyOutputDir "dist\\installer"
#endif

[Setup]
AppId={{D77E8926-2E9A-4D7A-BE2E-32B4D4F8B8E3}
AppName=Gaming Timer Desktop Agent
AppVersion={#MyAppVersion}
AppPublisher=Gaming Timer
DefaultDirName={localappdata}\GamingTimerDesktopAgent
DefaultGroupName=Gaming Timer
DisableProgramGroupPage=yes
OutputDir={#MyOutputDir}
OutputBaseFilename=GamingTimerDesktopAgent-Setup-{#MyAppVersion}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
CloseApplicationsFilter=GamingTimerDesktopAgent.exe
DisableDirPage=yes
UninstallDisplayIcon={app}\GamingTimerDesktopAgent.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "autostart"; Description: "Start Gaming Timer when Windows logs in"; GroupDescription: "Startup options:"; Flags: checkedonce

[Files]
Source: "{#MyBundleDir}\\GamingTimerDesktopAgent.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\GamingTimerBackend.exe"; DestDir: "{app}"; Flags: ignoreversion
; onlyifdoesntexist: never clobber parent config / phone URL on reinstall
Source: "{#MyBundleDir}\\desktop_agent.env"; DestDir: "{app}"; Flags: onlyifdoesntexist
Source: "{#MyBundleDir}\\Run-GamingTimer-Agent.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\Run-GamingTimer-Backend.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\Enable-Backend-Autostart.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\Disable-Backend-Autostart.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\Setup-Tailscale-Funnel.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\Setup-Tailscale-Funnel.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\Open-Phone-Dashboard.url"; DestDir: "{app}"; Flags: onlyifdoesntexist
Source: "{#MyBundleDir}\\Phone-Install-Instructions.txt"; DestDir: "{app}"; Flags: onlyifdoesntexist
Source: "{#MyBundleDir}\\INSTALL-INSTRUCTIONS.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBundleDir}\\alarm-sounds\\*"; DestDir: "{app}\\alarm-sounds"; Flags: ignoreversion recursesubdirs createallsubdirs
; Runtime data (backend-data) is created by the app and must never be installed over.

[Icons]
Name: "{autoprograms}\\Gaming Timer Agent"; Filename: "{app}\\Run-GamingTimer-Agent.cmd"
Name: "{autodesktop}\\Gaming Timer Agent"; Filename: "{app}\\Run-GamingTimer-Agent.cmd"; Tasks: desktopicon
Name: "{userstartup}\\Gaming Timer Agent"; Filename: "{app}\\Run-GamingTimer-Agent.cmd"; Tasks: autostart

[Run]
Filename: "{app}\\Enable-Backend-Autostart.cmd"; Flags: runhidden postinstall skipifsilent
Filename: "{app}\\Setup-Tailscale-Funnel.cmd"; Flags: postinstall skipifsilent nowait
Filename: "{app}\\Run-GamingTimer-Backend.cmd"; Flags: runhidden postinstall skipifsilent nowait
Filename: "{app}\\Run-GamingTimer-Agent.cmd"; Description: "Launch Gaming Timer Agent now"; Flags: nowait postinstall skipifsilent
