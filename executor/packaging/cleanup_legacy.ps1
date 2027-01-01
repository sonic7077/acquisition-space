$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%.acquisition-vcat-agent\app\vcat_agent.py%' OR CommandLine LIKE '%.acquisition-vcat-agent\start-agent.cmd%'" | ForEach-Object {
  Stop-Process -Id $_.ProcessId -Force
}
# Clear legacy single-file hot-upgrade overlay on fresh/overwrite install (preserves credentials, profiles & plugins)
$LegacyRuntimeDir = Join-Path $env:USERPROFILE ".acquisition-vcat-agent\runtime"
if (Test-Path $LegacyRuntimeDir) {
  Remove-Item -Recurse -Force $LegacyRuntimeDir
}
# Clean up any move-aside _old_* backup directories left by atomic overwrite installs
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Get-ChildItem -Path $AppDir -Directory -Filter "_old_*" | ForEach-Object {
  Remove-Item -Recurse -Force $_.FullName
}
exit 0
