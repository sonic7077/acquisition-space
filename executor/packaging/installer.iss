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
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: ".build-windows\dist\AcquisitionAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "cleanup_legacy.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "uninstall_cleanup.ps1"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
; Auto-start at user logon (no console window)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AcquisitionAgent"; ValueData: """{app}\AcquisitionAgent.exe"""; Flags: uninsdeletevalue
; Custom protocol handler: acq-vcat-agent://pair?... / repair?... / start / uninstall
Root: HKCU; Subkey: "Software\Classes\acq-vcat-agent"; ValueType: string; ValueName: ""; ValueData: "URL:Acquisition Vcat Agent"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\acq-vcat-agent"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\acq-vcat-agent\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\AcquisitionAgent.exe"" --handle-url ""%1"""

[Run]
; Take over legacy CLI scheduled task/processes cleanly before starting GUI tray app (preserves credentials & MCP token)
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\cleanup_legacy.ps1"""; Flags: runhidden waituntilterminated
; Launch immediately in tray mode (enters unpaired standby or resumes existing credentials)
Filename: "{app}\AcquisitionAgent.exe"; Description: "启动获客空间本机执行端（后台托盘运行）"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Full cleanup of BOTH GUI app and any legacy CLI scheduled task, state dir, and user env vars (never touches ~/.vcat)
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\uninstall_cleanup.ps1"""; Flags: runhidden waituntilterminated

[Code]
function IsFileLockedForWrite(const FilePath: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if not FileExists(FilePath) then
    Exit;
  try
    Stream := TFileStream.Create(FilePath, fmOpenReadWrite);
    Stream.Free;
  except
    Result := True;
  end;
end;

function IsAppDirLocked(const AppDir: String): Boolean;
var
  TargetExe: String;
  FindRec: TFindRec;
  InternalDir: String;
begin
  Result := False;
  TargetExe := AddBackslash(AppDir) + 'AcquisitionAgent.exe';
  if IsFileLockedForWrite(TargetExe) then
  begin
    Result := True;
    Exit;
  end;
  InternalDir := AddBackslash(AppDir) + '_internal';
  if DirExists(InternalDir) and FindFirst(AddBackslash(InternalDir) + 'python3*.dll', FindRec) then
  begin
    try
      repeat
        if IsFileLockedForWrite(AddBackslash(InternalDir) + FindRec.Name) then
        begin
          Result := True;
          Exit;
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

function StopRunningAgentAndWait(const TargetExe: String): Boolean;
var
  ResultCode: Integer;
  Attempt: Integer;
  StillRunning: Boolean;
  AppDir: String;
begin
  Result := True;
  StillRunning := False;
  AppDir := ExtractFileDir(TargetExe);

  { Proactively stop any running AcquisitionAgent.exe (and child worker processes) before Inno Setup
    runs Restart Manager / file replacement, because the pystray tray app does not respond to
    WM_CLOSE / Restart Manager shutdown signals. }
  for Attempt := 1 to 24 do
  begin
    ResultCode := -1;
    if Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM AcquisitionAgent.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    begin
      { taskkill exit code 128 = process not found; 0 = terminated successfully }
      StillRunning := (ResultCode <> 128);
      if (ResultCode = 128) and (not IsAppDirLocked(AppDir)) then
      begin
        Result := True;
        Exit;
      end;
    end
    else
    begin
      { Fallback if taskkill invocation itself failed: rely on file-lock check }
      if not IsAppDirLocked(AppDir) then
      begin
        Result := True;
        Exit;
      end;
    end;
    Sleep(300);
  end;

  if IsAppDirLocked(AppDir) or StillRunning then
    Result := False;
end;

function TryMoveAsideLockedInstall(const AppDir: String): Boolean;
var
  BackupDir: String;
  OldExe: String;
  OldInternal: String;
begin
  Result := False;
  if not DirExists(AppDir) then
    Exit;
  BackupDir := AddBackslash(AppDir) + '_old_' + GetDateTimeString('yyyymmddhhnnss', '', '');
  if not ForceDirectories(BackupDir) then
    Exit;
  OldExe := AddBackslash(AppDir) + 'AcquisitionAgent.exe';
  OldInternal := AddBackslash(AppDir) + '_internal';
  if FileExists(OldExe) then
    RenameFile(OldExe, AddBackslash(BackupDir) + 'AcquisitionAgent.exe');
  if DirExists(OldInternal) then
    RenameFile(OldInternal, AddBackslash(BackupDir) + '_internal');
  Result := not IsAppDirLocked(AppDir);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  AppDir: String;
  TargetExe: String;
begin
  Result := '';
  AppDir := ExpandConstant('{app}');
  TargetExe := AddBackslash(AppDir) + 'AcquisitionAgent.exe';
  if not StopRunningAgentAndWait(TargetExe) then
  begin
    { Windows allows renaming locked image files aside while AV/Explorer holds handles;
      try atomic move-aside before surfacing an error to the user. }
    if TryMoveAsideLockedInstall(AppDir) then
      Exit;
    Result :=
      '无法自动关闭正在运行的「获客空间本机执行端」(AcquisitionAgent.exe)，或目标文件仍被占用：' + #13#10 +
      TargetExe + #13#10#13#10 +
      '请先在右下角系统托盘右键退出「获客空间执行端」，或在任务管理器中结束所有 AcquisitionAgent.exe 进程（如被杀毒软件锁定请暂时放行），然后再重新运行安装程序。';
  end;
end;

function InitializeUninstall(): Boolean;
var
  TargetExe: String;
begin
  TargetExe := AddBackslash(ExpandConstant('{app}')) + 'AcquisitionAgent.exe';
  StopRunningAgentAndWait(TargetExe);
  Result := True;
end;
