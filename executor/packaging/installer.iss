; Inno Setup script for Acquisition Space 1:1 Local Companion Agent (Windows x64)
; User-level installation (no UAC admin prompt required) with legacy CLI migration and full cleanup on uninstall.

#ifndef AppVersion
  #define AppVersion "3.1.0"
#endif

[Setup]
AppId={{8E9F4A5C-2A1D-4E53-9B93-3B61C632E8F1}
AppName=获客空间本机执行端
AppVersion={#AppVersion}
AppPublisher=获客空间
DefaultDirName={localappdata}\AcquisitionAgent
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\.data\agent-installers
OutputBaseFilename=AcquisitionAgent-Windows-x64-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: ".build-windows\dist\AcquisitionAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Registry]
; Auto-start at user logon (no console window)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AcquisitionAgent"; ValueData: """{app}\AcquisitionAgent.exe"""; Flags: uninsdeletevalue
; Custom protocol handler: acq-vcat-agent://pair?... / repair?... / start / uninstall
Root: HKCU; Subkey: "Software\Classes\acq-vcat-agent"; ValueType: string; ValueName: ""; ValueData: "URL:Acquisition Vcat Agent"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\acq-vcat-agent"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\acq-vcat-agent\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\AcquisitionAgent.exe"" --handle-url ""%1"""

[Run]
; Take over legacy CLI scheduled task/processes cleanly before starting GUI tray app (preserves credentials & MCP token)
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command ""Unregister-ScheduledTask -TaskName 'AcquisitionVcatAgent' -Confirm:$false -ErrorAction SilentlyContinue; Get-CimInstance Win32_Process -Filter \""CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'\"\" -ErrorAction SilentlyContinue | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"""; Flags: runhidden waituntilterminated
; Launch immediately in tray mode (enters unpaired standby or resumes existing credentials)
Filename: "{app}\AcquisitionAgent.exe"; Description: "启动获客空间本机执行端（后台托盘运行）"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Full cleanup of BOTH GUI app and any legacy CLI scheduled task, state dir, and user env vars (never touches ~/.vcat)
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command ""Unregister-ScheduledTask -TaskName 'AcquisitionVcatAgent' -Confirm:$false -ErrorAction SilentlyContinue; Get-Process -Name 'AcquisitionAgent' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue; Get-CimInstance Win32_Process -Filter \""CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'\"\" -ErrorAction SilentlyContinue | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}; $sd=Join-Path $env:USERPROFILE '.acquisition-vcat-agent'; if(Test-Path $sd){{ Remove-Item -Path $sd -Recurse -Force -ErrorAction SilentlyContinue }}; @('ACQ_VCAT_AGENT_HOME','ACQ_VCAT_AGENT_BIN','ACQ_VCAT_AGENT_PYTHON','VCAT_SERVER_URL') | ForEach-Object {{ [Environment]::SetEnvironmentVariable($_,$null,'User') }}"""; Flags: runhidden waituntilterminated
